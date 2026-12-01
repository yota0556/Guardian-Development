"""Central entitlement foundation."""

from datetime import datetime, timezone
from seat_capacity import effective_seat_capacity

from flask import (
    request,
    render_template,
    redirect,
    url_for,
    abort,
    jsonify,
    flash
)

from flask_login import login_required, current_user
from sqlalchemy import or_, and_, case, func, text

from management import db, admin, Product, limiter
from accounts import account_available

from accounts import (
    Customer,
    Company,
    accounts,
    company_admin,
    CompanyCode
)


KINDS = (
    'subscription',
    'lifetime',
    'complimentary',
    'trial',
    'tester',
    'developer'
)

ACTOR_TYPES = (
    'administrator',
    'company',
    'stripe',
    'system'
)


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# =========================================================
# DATABASE MODELS
# =========================================================

class License(db.Model):

    __tablename__ = 'guardian_license'

    id = db.Column(db.Integer, primary_key=True)

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        index=True
    )

    company_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_company.id'),
        index=True
    )

    product = db.Column(
        db.String(80),
        db.ForeignKey('product.slug'),
        index=True
    )

    kind = db.Column(
        db.String(20),
        nullable=False
    )

    source = db.Column(
        db.String(20),
        nullable=False,
        default='manual'
    )

    seat_count = db.Column(
        db.Integer,
        nullable=False,
        default=1,
        server_default='1'
    )

    expires = db.Column(db.DateTime)

    revoked = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    suspended = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        server_default=db.false()
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    __table_args__ = (

        db.CheckConstraint(
            '(customer_id IS NULL) <> (company_id IS NULL)'
        ),

        db.CheckConstraint(
            'seat_count >= 1 AND '
            '(customer_id IS NULL OR seat_count = 1)'
        ),

        db.CheckConstraint(
            "product IS NOT NULL OR "
            "(kind = 'developer' AND customer_id IS NOT NULL)"
        ),

        db.CheckConstraint(
            "kind IN ('subscription','lifetime',"
            "'complimentary','trial','tester','developer')"
        ),

        db.CheckConstraint(
            "source IN ('manual','stripe')"
        ),

    )

    @property
    def active(self):

        return (
            not self.revoked
            and not self.suspended
            and (
                self.expires is None
                or self.expires > now()
            )
        )


class Assignment(db.Model):

    __tablename__ = 'guardian_license_assignment'

    license_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_license.id'),
        primary_key=True
    )

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        primary_key=True
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )


class LicenseAudit(db.Model):

    __tablename__ = 'guardian_license_audit'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    license_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_license.id'),
        nullable=False,
        index=True
    )

    actor = db.Column(
        db.String(120),
        nullable=False
    )

    action = db.Column(
        db.String(500),
        nullable=False
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    actor_type = db.Column(
        db.String(20),
        nullable=False,
        server_default='legacy'
    )

    actor_id = db.Column(db.String(120))

    actor_name = db.Column(db.String(150))

    before_values = db.Column(db.JSON)

    after_values = db.Column(db.JSON)

    reason = db.Column(db.Text)

    external_event_id = db.Column(db.String(255))


# =========================================================
# AUDIT SERVICES
# =========================================================

def snapshot(lic):

    return {
        'kind': lic.kind,
        'seat_count': lic.seat_count,
        'expires': (
            lic.expires.isoformat()
            if lic.expires else None
        ),
        'suspended': bool(lic.suspended),
        'revoked': bool(lic.revoked)
    }


def record(
    lic,
    actor,
    action,
    *,
    actor_type,
    actor_id=None,
    before=None,
    after=None,
    reason=None,
    external_event_id=None
):

    if actor_type not in ACTOR_TYPES:
        raise ValueError('Invalid audit actor type')

    db.session.flush()

    db.session.add(
        LicenseAudit(
            license_id=lic.id,
            actor=str(actor)[:120],
            actor_type=actor_type,
            actor_id=(
                str(actor_id)
                if actor_id is not None else None
            ),
            actor_name=str(actor)[:150],
            action=action,
            before_values=before,
            after_values=after,
            reason=reason,
            external_event_id=external_event_id
        )
    )


def admin_record(lic, action, **kwargs):

    record(
        lic,
        current_user.username,
        action,
        actor_type='administrator',
        actor_id=current_user.id,
        **kwargs
    )


# =========================================================
# CENTRAL LICENSE MUTATION SERVICE
# =========================================================

def change_license(
    lic,
    action,
    *,
    actor_type,
    actor_id,
    actor_name,
    changes=None,
    reason=None,
    external_event_id=None
):

    # Caller must lock the license row and commit
    # the transaction after this service returns.

    changes = changes or {}

    if actor_type not in (
        'administrator',
        'stripe',
        'system'
    ):
        raise ValueError('Invalid mutation actor')

    if lic.revoked:
        raise ValueError(
            'Revoked licenses cannot be modified'
        )

    if actor_type == 'stripe':

        allowed = {
            'kind',
            'seat_count',
            'expires'
        }

        if lic.source != 'stripe':
            raise ValueError('Not a Stripe license')

    else:

        allowed = {
            'kind',
            'seat_count',
            'expires',
            'suspended',
            'revoked'
        }

    if not set(changes).issubset(allowed):
        raise ValueError('Change not permitted')

    if (
        actor_type == 'administrator'
        and lic.source == 'stripe'
        and set(changes) - {'suspended'}
    ):
        raise ValueError(
            'Billing fields are Stripe managed'
        )

    before = snapshot(lic)

    kind = changes.get('kind', lic.kind)

    seats = changes.get(
        'seat_count',
        lic.seat_count
    )

    expires = changes.get(
        'expires',
        lic.expires
    )

    if kind not in KINDS:
        raise ValueError('Invalid license type')

    if (
        not isinstance(seats, int)
        or not 1 <= seats <= 100000
    ):
        raise ValueError('Invalid seat count')

    if lic.customer_id and seats != 1:
        raise ValueError(
            'Personal licenses must have exactly one seat'
        )

    if not lic.product and kind != 'developer':
        raise ValueError(
            'All-product licenses must remain developer licenses'
        )

    if kind in (
        'trial',
        'tester',
        'subscription'
    ) and expires is None:

        raise ValueError('Expiration required')

    if kind in (
        'lifetime',
        'developer'
    ) and expires is not None:

        raise ValueError(
            'This license type cannot expire'
        )

    assigned_count = Assignment.query.filter_by(
        license_id=lic.id
    ).count()

    if seats < assigned_count:

        raise ValueError(
            'Remove excess seat assignments first'
        )

    for key, value in changes.items():

        setattr(lic, key, value)

    after = snapshot(lic)

    if before != after:

        record(
            lic,
            actor_name,
            action,
            actor_type=actor_type,
            actor_id=actor_id,
            before=before,
            after=after,
            reason=reason,
            external_event_id=external_event_id
        )

    return before != after


# =========================================================
# CUSTOMER ENTITLEMENTS
# =========================================================


def entitlements(user):

    from financial_access import (
        exclude_financially_restricted_licenses
    )

    if not account_available(user):

        return []

    assigned = (

        db.session.query(Assignment.license_id)

        .filter_by(customer_id=user.id)

    )

    query = (

        License.query

        .filter_by(

            revoked=False,

            suspended=False

        )

        .filter(

            or_(

                License.expires.is_(None),

                License.expires > now()

            )

        )

    )

    if user.company_id:

        query = query.filter(

            License.company_id == user.company_id,

            License.id.in_(assigned)

        )

    else:

        query = query.filter(

            License.customer_id == user.id

        )

    query = exclude_financially_restricted_licenses(

        query,

        License

    )

    return query.all()

def licensed(user, product):

    return any(
        lic.product is None
        or lic.product == product
        for lic in entitlements(user)
    )


def library(user):

    grants = entitlements(user)

    return [
        product
        for product in Product.query.order_by(
            Product.slug
        ).all()
        if any(
            lic.product is None
            or lic.product == product.slug
            for lic in grants
        )
    ]


# =========================================================
# GLOBAL LICENSE STATISTICS
# =========================================================

def license_statistics():

    current_time = now()

    active_condition = and_(
        License.revoked.is_(False),
        License.suspended.is_(False),
        or_(
            License.expires.is_(None),
            License.expires > current_time
        )
    )

    return {

        'total': License.query.count(),

        'active': License.query.filter(
            active_condition
        ).count(),

        'manual': License.query.filter_by(
            source='manual'
        ).count(),

        'company': License.query.filter(
            License.company_id.isnot(None)
        ).count(),

        'revoked': License.query.filter_by(
            revoked=True
        ).count(),

        'suspended': License.query.filter_by(
            revoked=False,
            suspended=True
        ).count(),

        'expired': License.query.filter(
            License.revoked.is_(False),
            License.suspended.is_(False),
            License.expires.isnot(None),
            License.expires <= current_time
        ).count()

    }


# =========================================================
# LICENSE SEARCH HELPERS
# =========================================================

def search_pattern(value):

    escaped = (
        value.replace('\\', '\\\\')
             .replace('%', '\\%')
             .replace('_', '\\_')
    )

    return f'%{escaped}%'


def private_json(data):

    response = jsonify(data)

    response.headers['Cache-Control'] = (
        'no-store, private'
    )

    return response


# =========================================================
# EXISTING LICENSE SEARCH AND PAGINATION
# =========================================================

def license_search_context():

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    status = request.args.get(
        'status', ''
    ).strip()

    product = request.args.get(
        'product', ''
    ).strip()

    kind = request.args.get(
        'kind', ''
    ).strip()

    page = request.args.get(
        'page', 1, type=int
    )

    page = max(1, min(page, 1000000))

    current_time = now()

    query = (
        License.query
        .outerjoin(
            Customer,
            License.customer_id == Customer.id
        )
        .outerjoin(
            Company,
            License.company_id == Company.id
        )
        .outerjoin(
            CompanyCode,
            CompanyCode.company_id == Company.id
        )
        .outerjoin(
            Product,
            License.product == Product.slug
        )
    )

    if search:

        pattern = search_pattern(search)

        conditions = [

            Customer.name.ilike(
                pattern, escape='\\'
            ),

            Customer.username.ilike(
                pattern, escape='\\'
            ),

            Customer.email.ilike(
                pattern, escape='\\'
            ),

            Company.name.ilike(
                pattern, escape='\\'
            ),

            CompanyCode.code.ilike(
                pattern, escape='\\'
            ),

            Product.slug.ilike(
                pattern, escape='\\'
            ),

            Product.data['name'].as_string().ilike(
                pattern, escape='\\'
            ),

            License.kind.ilike(
                pattern, escape='\\'
            ),

            License.source.ilike(
                pattern, escape='\\'
            )

        ]

        license_number = search.removeprefix('#')

        if (
            license_number.isascii()
            and license_number.isdigit()
            and len(license_number) <= 10
        ):

            numeric_id = int(license_number)

            if numeric_id <= 2147483647:

                conditions.append(
                    License.id == numeric_id
                )

        if search.casefold() == 'all products':

            conditions.append(
                License.product.is_(None)
            )

        query = query.filter(
            or_(*conditions)
        )

    if status == 'active':

        query = query.filter(
            License.revoked.is_(False),
            License.suspended.is_(False),
            or_(
                License.expires.is_(None),
                License.expires > current_time
            )
        )

    elif status == 'expired':

        query = query.filter(
            License.revoked.is_(False),
            License.suspended.is_(False),
            License.expires.isnot(None),
            License.expires <= current_time
        )

    elif status == 'suspended':

        query = query.filter(
            License.revoked.is_(False),
            License.suspended.is_(True)
        )

    elif status == 'revoked':

        query = query.filter(
            License.revoked.is_(True)
        )

    if product == '__all_products__':

        query = query.filter(
            License.product.is_(None)
        )

    elif product:

        query = query.filter(
            License.product == product
        )

    if kind in KINDS:

        query = query.filter(
            License.kind == kind
        )

    query = query.order_by(
        License.created.desc(),
        License.id.desc()
    )

    pagination = query.paginate(
        page=page,
        per_page=10,
        error_out=False
    )

    if pagination.pages and page > pagination.pages:

        pagination = query.paginate(
            page=pagination.pages,
            per_page=10,
            error_out=False
        )

    licenses = pagination.items

    customer_ids = {
        lic.customer_id
        for lic in licenses
        if lic.customer_id
    }

    company_ids = {
        lic.company_id
        for lic in licenses
        if lic.company_id
    }

    product_ids = {
        lic.product
        for lic in licenses
        if lic.product
    }

    people = (
        Customer.query
        .filter(Customer.id.in_(customer_ids))
        .all()
        if customer_ids else []
    )

    companies = (
        Company.query
        .filter(Company.id.in_(company_ids))
        .all()
        if company_ids else []
    )

    license_products = (
        Product.query
        .filter(Product.slug.in_(product_ids))
        .all()
        if product_ids else []
    )

    company_codes = (
        CompanyCode.query
        .filter(CompanyCode.company_id.in_(company_ids))
        .all()
        if company_ids else []
    )

    return {

        'licenses': licenses,

        'pagination': pagination,

        'people': {
            person.id: person
            for person in people
        },

        'companies': {
            company.id: company
            for company in companies
        },

        'company_codes': {
            item.company_id: item.code
            for item in company_codes
        },

        'license_products': {
            item.slug: item
            for item in license_products
        },

        'search': search,

        'status_filter': status,

        'product_filter': product,

        'kind_filter': kind

    }


# =========================================================
# ADMIN LICENSE MANAGEMENT
# =========================================================

@admin.route('/licenses', methods=['GET', 'POST'])
@login_required
@limiter.limit('30 per minute', methods=['POST'])
def licenses():

    if request.method == 'POST':

        kind = request.form.get('kind')

        product = (
            request.form.get('product') or None
        )

        holder = request.form.get('holder', '')

        try:

            seats = int(
                request.form.get('seats', '1')
            )

        except ValueError:

            abort(400)

        if kind not in KINDS:
            abort(400)

        if not 1 <= seats <= 100000:
            abort(400)

        if product and not db.session.get(
            Product, product
        ):
            abort(400)

        customer = None
        company = None

        if holder.startswith('person:'):

            customer = db.session.get(
                Customer,
                holder[7:]
            )

            if (
                not customer
                or customer.company_id
                or seats != 1
            ):
                abort(400)

        elif holder.startswith('company:'):

            company = db.session.get(
                Company,
                holder[8:]
            )

            if not company:
                abort(400)

        else:

            abort(400)

        if not product and (
            kind != 'developer'
            or not customer
        ):
            abort(400)

        raw = request.form.get(
            'expires', ''
        ).strip()

        try:

            expires = (
                datetime.fromisoformat(raw)
                if raw else None
            )

        except ValueError:

            abort(400)

        if expires and (
            expires.tzinfo is not None
            or expires <= now()
        ):
            abort(400)

        if kind in (
            'trial',
            'tester',
            'subscription'
        ) and not expires:

            abort(400)

        if kind in (
            'lifetime',
            'developer'
        ) and expires:

            abort(400)

        note = request.form.get('creation_note','').strip()
        if len(note)>2000: abort(400)
        auto_owner = request.form.get('auto_owner') == '1'
        if auto_owner and not company: abort(400)
        owner = None
        if auto_owner:
            owner = Customer.query.filter_by(company_id=company.id, role='owner').with_for_update().first()
            if not owner or not account_available(owner): abort(400, 'Company owner is unavailable')
        lic = License(

            customer_id=(
                customer.id if customer else None
            ),

            company_id=(
                company.id if company else None
            ),

            product=product,

            kind=kind,

            seat_count=seats,

            expires=expires,

            source='manual',

            suspended=False,

            revoked=False

        )

        db.session.add(lic)

        db.session.flush()

        admin_record(
            lic,
            'Created manual license',
            after=snapshot(lic), reason=note or None
        )

        if owner:
            db.session.add(Assignment(license_id=lic.id, customer_id=owner.id))
            admin_record(lic, 'Assigned owner seat', after={'assigned_customer':owner.id})
        db.session.commit()

        return redirect(
            url_for('admin.licenses')
        )

    context = license_search_context()

    return render_template(

        'admin_licenses.html',

        **context,

        stats=license_statistics(),

        products=Product.query.order_by(
            Product.slug
        ).all(),

        kinds=KINDS

    )


# =========================================================
# LIVE EXISTING LICENSE SEARCH
# =========================================================

@admin.get('/licenses/search')
@login_required
@limiter.limit('120 per minute')
def search_licenses():

    context = license_search_context()

    html = render_template(
        'admin_license_results.html',
        **context
    )

    pagination = context['pagination']

    return private_json({

        'html': html,

        'total': pagination.total,

        'page': pagination.page,

        'pages': pagination.pages,

        'per_page': pagination.per_page

    })


# =========================================================
# LIVE LICENSE HOLDER AUTOCOMPLETE
# =========================================================

@admin.get('/licenses/holders/search')
@login_required
@limiter.limit('120 per minute')
def search_license_holders():

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    if len(search) < 2:

        return private_json([])

    pattern = search_pattern(search)

    term = search.casefold()

    personal_exact = or_(
        func.lower(Customer.name) == term,
        func.lower(Customer.username) == term,
        func.lower(Customer.email) == term
    )

    people = (
        Customer.query
        .filter(Customer.company_id.is_(None))
        .filter(
            or_(
                Customer.name.ilike(
                    pattern, escape='\\'
                ),
                Customer.username.ilike(
                    pattern, escape='\\'
                ),
                Customer.email.ilike(
                    pattern, escape='\\'
                )
            )
        )
        .order_by(
            case(
                (personal_exact, 0),
                else_=1
            ),
            Customer.name,
            Customer.id
        )
        .limit(10)
        .all()
    )

    company_exact = or_(
        func.lower(Company.name) == term,
        CompanyCode.code == search
    )

    companies = (
        db.session.query(
            Company,
            CompanyCode.code
        )
        .outerjoin(
            CompanyCode,
            CompanyCode.company_id == Company.id
        )
        .filter(
            or_(
                Company.name.ilike(
                    pattern, escape='\\'
                ),
                CompanyCode.code.ilike(
                    pattern, escape='\\'
                )
            )
        )
        .order_by(
            case(
                (company_exact, 0),
                else_=1
            ),
            Company.name,
            Company.id
        )
        .limit(10)
        .all()
    )

    results = []

    from customer_admin import (
        is_guardian_suspended,
        get_suspension
    )

    for person in people:

        if is_guardian_suspended(person):

            status = 'Guardian suspended'

        elif not person.enabled:

            status = 'Disabled'

        elif not person.verified:

            status = 'Pending verification'

        else:

            status = 'Active'

        exact = term in (
            person.name.casefold(),
            person.username.casefold(),
            person.email.casefold()
        )

        results.append({

            'value': f'person:{person.id}',

            'type': 'Personal',

            'name': person.name,

            'detail': (
                f'@{person.username} · {person.email}'
            ),

            'status': status,

            '_exact': exact

        })

    for company, code in companies:

        exact = (
            company.name.casefold() == term
            or code == search
        )

        suspension = get_suspension(
            'company',
            company.id
        )

        results.append({

            'value': f'company:{company.id}',

            'type': 'Company',

            'name': company.name,

            'detail': (
                f'Company ID: {code}'
                if code else 'Company account'
            ),

            'status': (
                'Guardian suspended'
                if suspension else 'Active'
            ),

            '_exact': exact

        })

    results.sort(
        key=lambda item: (
            not item['_exact'],
            item['name'].casefold(),
            item['value']
        )
    )

    results = results[:10]

    for item in results:

        item.pop('_exact', None)

    return private_json(results)


# =========================================================
# INDIVIDUAL LICENSE MANAGEMENT
# =========================================================

@admin.route(
    '/licenses/<int:lid>',
    methods=['GET', 'POST']
)
@login_required
@limiter.limit('30 per minute', methods=['POST'])
def license_detail(lid):

    if request.method == 'POST':

        lic = (
            License.query
            .filter_by(id=lid)
            .with_for_update()
            .first_or_404()
        )

        action = request.form.get('action')

        reason = request.form.get(
            'reason', ''
        ).strip()

        if not reason or len(reason) > 2000:

            flash(
                'A reason or note of 1–2000 '
                'characters is required.',
                'error'
            )

            return redirect(
                url_for(
                    'admin.license_detail',
                    lid=lid
                )
            )

        try:

            if action == 'note':

                admin_record(
                    lic,
                    'Administrative note',
                    reason=reason
                )

            else:

                if (
                    action == 'edit'
                    and lic.source == 'manual'
                ):

                    raw = request.form.get(
                        'expires', ''
                    ).strip()

                    expires = (
                        datetime.fromisoformat(raw)
                        if raw else None
                    )

                    if expires and (
                        expires.tzinfo is not None
                        or (
                            expires != lic.expires
                            and expires <= now()
                        )
                    ):

                        raise ValueError(
                            'Use a future UTC expiration'
                        )

                    changes = {

                        'kind': request.form.get(
                            'kind'
                        ),

                        'seat_count': int(
                            request.form.get('seats', '')
                        ),

                        'expires': expires

                    }

                elif action in (
                    'suspend',
                    'reinstate'
                ):

                    changes = {
                        'suspended': action == 'suspend'
                    }

                elif (
                    action == 'revoke'
                    and lic.source == 'manual'
                ):

                    changes = {
                        'revoked': True
                    }

                else:

                    raise ValueError(
                        'Action not permitted'
                    )

                action_names = {

                    'edit': 'Edited license',

                    'suspend': 'Suspended license',

                    'reinstate': 'Reinstated license',

                    'revoke': 'Revoked license'

                }

                change_license(

                    lic,

                    action_names[action],

                    actor_type='administrator',

                    actor_id=current_user.id,

                    actor_name=current_user.username,

                    changes=changes,

                    reason=reason

                )

            db.session.commit()

            flash(
                'License updated.',
                'success'
            )

        except ValueError as exc:

            db.session.rollback()

            flash(
                str(exc),
                'error'
            )

        return redirect(
            url_for(
                'admin.license_detail',
                lid=lid
            )
        )

    lic = db.get_or_404(License, lid)

    holder = (

        db.session.get(
            Customer,
            lic.customer_id
        )

        if lic.customer_id else

        db.session.get(
            Company,
            lic.company_id
        )

    )

    product = (
        db.session.get(Product, lic.product)
        if lic.product else None
    )

    assigned = (
        Customer.query
        .join(
            Assignment,
            Assignment.customer_id == Customer.id
        )
        .filter(
            Assignment.license_id == lid
        )
        .order_by(Customer.name)
        .all()
    )

    q = request.args.get(
        'q', ''
    ).strip()[:150]

    actor_type = request.args.get(
        'actor_type', ''
    )

    query = LicenseAudit.query.filter_by(
        license_id=lid
    )

    if actor_type in (
        'legacy',
        *ACTOR_TYPES
    ):

        query = query.filter_by(
            actor_type=actor_type
        )

    if q:

        pattern = search_pattern(q)

        query = query.filter(

            or_(

                LicenseAudit.action.ilike(
                    pattern, escape='\\'
                ),

                LicenseAudit.actor.ilike(
                    pattern, escape='\\'
                ),

                LicenseAudit.actor_name.ilike(
                    pattern, escape='\\'
                ),

                LicenseAudit.reason.ilike(
                    pattern, escape='\\'
                ),

                LicenseAudit.external_event_id.ilike(
                    pattern, escape='\\'
                )

            )

        )

    query = query.order_by(
        LicenseAudit.created.desc(),
        LicenseAudit.id.desc()
    )

    page = max(
        1,
        min(
            request.args.get('page', 1, type=int),
            1000000
        )
    )

    history = query.paginate(
        page=page,
        per_page=20,
        error_out=False
    )

    if history.pages and page > history.pages:

        history = query.paginate(
            page=history.pages,
            per_page=20,
            error_out=False
        )

    return render_template(

        'admin_license_detail.html',

        lic=lic,

        holder=holder,

        product=product,

        assigned=assigned,

        history=history,

        q=q,

        actor_type=actor_type,

        kinds=KINDS

    )


# =========================================================
# LEGACY LICENSE REVOCATION ENDPOINT
# =========================================================

@admin.post('/licenses/<int:lid>/revoke')
@login_required
def revoke_license(lid):

    # Direct administrators to the details page
    # so revocation requires an audit reason.

    db.get_or_404(License, lid)

    flash(
        'Enter a reason to permanently revoke this license.',
        'error'
    )

    return redirect(
        url_for(
            'admin.license_detail',
            lid=lid
        )
    )


# =========================================================
# COMPANY LICENSE MANAGEMENT
# =========================================================


# =========================================================
# COMPANY LICENSE MANAGEMENT
# =========================================================

COMPANY_LICENSE_PAGE_SIZE = 10


# =========================================================
# SEARCH AND PAGINATION HELPERS
# =========================================================

def company_license_search_pattern(value):

    value = (
        value.replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )

    return f'%{value}%'


def company_license_pagination(total, page):

    page_size = COMPANY_LICENSE_PAGE_SIZE

    pages = max(
        1,
        (total + page_size - 1) // page_size
    )

    page = min(
        max(1, page),
        pages
    )

    offset = (page - 1) * page_size

    return {
        'page': page,
        'pages': pages,
        'total': total,
        'offset': offset,
        'first': offset + 1 if total else 0,
        'last': min(offset + page_size, total),
        'has_prev': page > 1,
        'has_next': page < pages,
        'prev_num': max(1, page - 1),
        'next_num': min(pages, page + 1)
    }


def company_license_product_name(lic, product):

    if product:

        return (
            product.data.get('name')
            or product.data.get('title')
            or product.slug
        )

    return lic.product or 'All software'


def company_license_status(lic):

    if lic.revoked:
        return 'revoked'

    if lic.suspended:
        return 'suspended'

    if not lic.active:
        return 'expired'

    return 'active'


def company_license_search_conditions(search):

    pattern = company_license_search_pattern(
        search
    )

    conditions = [
        License.product.ilike(
            pattern,
            escape='\\'
        ),

        License.kind.ilike(
            pattern,
            escape='\\'
        ),

        Product.data['name'].as_string().ilike(
            pattern,
            escape='\\'
        ),

        Product.data['title'].as_string().ilike(
            pattern,
            escape='\\'
        )
    ]

    reference = search.lstrip('#')

    if (
        reference.isascii()
        and reference.isdigit()
        and len(reference) <= 10
    ):

        reference_id = int(reference)

        if reference_id <= 2147483647:

            if search.startswith('#'):

                return [
                    License.id == reference_id
                ]

            conditions.append(
                License.id == reference_id
            )

    return conditions


# =========================================================
# COMPANY LICENSE PAGE
# =========================================================

@accounts.route(
    '/company/licenses',
    methods=['GET', 'POST']
)
@limiter.limit('30 per minute', methods=['POST'])
def company_licenses():

    actor = company_admin()


    # =====================================================
    # ASSIGN OR REMOVE EMPLOYEE SEATS
    # =====================================================

    if request.method == 'POST':

        import json
        if request.form.get('action') == 'assign_bulk':
            try: ids = json.loads(request.form.get('customer_ids','[]'))
            except ValueError: abort(400)
            if not isinstance(ids,list) or not ids or len(ids)>1000 or any(not isinstance(i,str) or len(i)>32 for i in ids) or len(set(ids))!=len(ids): abort(400)
            users = Customer.query.filter(Customer.company_id==actor.company_id, Customer.id.in_(ids)).order_by(Customer.id).with_for_update().all()
            if len(users)!=len(ids) or any(not account_available(u) for u in users): abort(400)
            lic = License.query.filter_by(id=request.form.get('license_id',type=int),company_id=actor.company_id).with_for_update().first_or_404()
            if not lic.active: abort(400)
            existing = {a.customer_id for a in Assignment.query.filter_by(license_id=lic.id).all()}
            if existing.intersection(ids) or len(existing)+len(ids)>effective_seat_capacity(lic): abort(409, 'Seat availability changed; refresh and retry')
            for u in users:
                db.session.add(Assignment(license_id=lic.id,customer_id=u.id))
                record(lic,actor.name,'Assigned seat',actor_type='company',actor_id=actor.id,after={'assigned_customer':u.id})
            db.session.commit()
            flash(f'Assigned {len(users)} seats.', 'success')
            return redirect(url_for('accounts.company_licenses'))

        user = (
            Customer.query
            .filter_by(
                id=request.form.get('customer_id'),
                company_id=actor.company_id
            )
            .with_for_update()
            .first_or_404()
        )

        lic = (
            License.query
            .filter_by(
                id=request.form.get(
                    'license_id',
                    type=int
                ),
                company_id=actor.company_id
            )
            .with_for_update()
            .first_or_404()
        )

        assignment = db.session.get(
            Assignment,
            (lic.id, user.id)
        )

        action = request.form.get('action')


        # =================================================
        # REMOVE SEAT
        # =================================================

        if action == 'remove':

            if assignment:

                db.session.delete(assignment)

                record(

                    lic,

                    actor.name,

                    'Removed seat',

                    actor_type='company',

                    actor_id=actor.id,

                    before={
                        'assigned_customer': user.id
                    },

                    after={
                        'assigned_customer': None
                    }

                )


        # =================================================
        # ASSIGN SEAT
        # =================================================

        elif action == 'assign':

            if (
                not lic.active
                or not account_available(user)
            ):

                abort(400)

            if not assignment:

                assigned_count = (
                    Assignment.query
                    .filter_by(
                        license_id=lic.id
                    )
                    .count()
                )

                if assigned_count >= effective_seat_capacity(lic):

                    abort(409)

                db.session.add(

                    Assignment(

                        license_id=lic.id,

                        customer_id=user.id

                    )

                )

                record(

                    lic,

                    actor.name,

                    'Assigned seat',

                    actor_type='company',

                    actor_id=actor.id,

                    before={
                        'assigned_customer': None
                    },

                    after={
                        'assigned_customer': user.id
                    }

                )

        else:

            abort(400)

        db.session.commit()

        return redirect(
            url_for('accounts.company_licenses')
        )


    # =====================================================
    # SEARCH PARAMETERS
    # =====================================================

    search = request.args.get(
        'q',
        ''
    ).strip()[:150]

    status = request.args.get(
        'status',
        'active'
    )

    if status not in (
        'all',
        'active',
        'expired',
        'suspended',
        'revoked'
    ):

        status = 'active'

    page = max(
        1,
        request.args.get(
            'page',
            1,
            type=int
        )
    )

    current_time = now()


    # =====================================================
    # ACTIVE LICENSE CONDITION
    # =====================================================

    active_condition = and_(

        License.revoked.is_(False),

        License.suspended.is_(False),

        or_(

            License.expires.is_(None),

            License.expires > current_time

        )

    )


    # =====================================================
    # COMPANY LICENSE STATISTICS
    # =====================================================

    company_query = License.query.filter_by(
        company_id=actor.company_id
    )

    active_query = company_query.filter(
        active_condition
    )

    active_count = active_query.count()

    licensed_seats = (
        active_query
        .with_entities(
            func.sum(License.seat_count)
        )
        .scalar()
        or 0
    )

    assigned_seats = (
        db.session.query(
            func.count(Assignment.customer_id)
        )
        .join(
            License,
            License.id == Assignment.license_id
        )
        .filter(
            License.company_id == actor.company_id,
            active_condition
        )
        .scalar()
        or 0
    )

    stats = {

        'active_licenses': active_count,

        'licensed_seats': licensed_seats,

        'assigned_seats': assigned_seats,

        'available_seats': max(
            0,
            licensed_seats - assigned_seats
        )

    }


    # =====================================================
    # LICENSE QUERY
    # =====================================================

    query = (
        db.session.query(
            License,
            Product
        )
        .outerjoin(
            Product,
            Product.slug == License.product
        )
        .filter(
            License.company_id == actor.company_id
        )
    )


    # =====================================================
    # STATUS FILTERING
    # =====================================================

    if status == 'active':

        query = query.filter(
            active_condition
        )

    elif status == 'expired':

        query = query.filter(

            License.revoked.is_(False),

            License.suspended.is_(False),

            License.expires.is_not(None),

            License.expires <= current_time

        )

    elif status == 'suspended':

        query = query.filter(

            License.revoked.is_(False),

            License.suspended.is_(True)

        )

    elif status == 'revoked':

        query = query.filter(
            License.revoked.is_(True)
        )


    # =====================================================
    # LICENSE SEARCH
    # =====================================================

    if search:

        query = query.filter(
            or_(
                *company_license_search_conditions(
                    search
                )
            )
        )


    # =====================================================
    # LICENSE PAGINATION
    # =====================================================

    total = query.count()

    pagination = company_license_pagination(
        total,
        page
    )

    results = (
        query
        .order_by(

            case(
                (active_condition, 0),
                else_=1
            ),

            License.created.desc(),

            License.id.desc()

        )
        .offset(
            pagination['offset']
        )
        .limit(
            COMPANY_LICENSE_PAGE_SIZE
        )
        .all()
    )


    # =====================================================
    # ASSIGNMENT COUNTS
    # =====================================================

    license_ids = [

        lic.id

        for lic, product in results

    ]

    assignment_counts = {}

    if license_ids:

        assignment_counts = dict(

            db.session.query(

                Assignment.license_id,

                func.count(
                    Assignment.customer_id
                )

            )
            .filter(

                Assignment.license_id.in_(
                    license_ids
                )

            )
            .group_by(
                Assignment.license_id
            )
            .all()

        )


    # =====================================================
    # PREPARE LICENSE RESULTS
    # =====================================================

    licenses = []

    for lic, product in results:

        assigned = assignment_counts.get(
            lic.id,
            0
        )

        available = (
            max(
                0,
                lic.seat_count - assigned
            )
            if lic.active
            else 0
        )

        utilization = 0

        if lic.seat_count > 0:

            utilization = min(

                100,

                round(
                    assigned / lic.seat_count * 100
                )

            )

        licenses.append({

            'license': lic,

            'product_name': company_license_product_name(
                lic,
                product
            ),

            'status': company_license_status(
                lic
            ),

            'assigned': assigned,

            'available': available,

            'utilization': utilization

        })


    # =====================================================
    # RENDER COMPANY LICENSE PAGE
    # =====================================================

    return render_template(

        'customer_licenses.html',

        licenses=licenses,

        stats=stats,

        search=search,

        status=status,

        pagination=pagination

    )


# =========================================================
# COMPANY LICENSE EMPLOYEE QUERY
# =========================================================

def company_license_employee_query(
    actor,
    lic,
    mode,
    search
):

    from customer_admin import GuardianSuspension


    # Employees must belong to the current company.

    query = Customer.query.filter(
        Customer.company_id == actor.company_id
    )


    # Employees already assigned to this license.

    assigned = (
        db.session.query(
            Assignment.customer_id
        )
        .filter(
            Assignment.license_id == lic.id
        )
    )


    # =====================================================
    # ASSIGNED EMPLOYEES
    # =====================================================

    if mode == 'assigned':

        query = query.filter(
            Customer.id.in_(assigned)
        )


    # =====================================================
    # AVAILABLE EMPLOYEES
    # =====================================================

    else:

        suspended = (
            db.session.query(
                GuardianSuspension.target_id
            )
            .filter(
                GuardianSuspension.target_type == 'customer'
            )
        )

        query = query.filter(

            Customer.enabled.is_(True),

            Customer.verified.is_(True),

            ~Customer.id.in_(assigned),

            ~Customer.id.in_(suspended)

        )


    # =====================================================
    # EMPLOYEE SEARCH
    # =====================================================

    if search:

        pattern = company_license_search_pattern(
            search
        )

        query = query.filter(

            or_(

                Customer.name.ilike(
                    pattern,
                    escape='\\'
                ),

                Customer.username.ilike(
                    pattern,
                    escape='\\'
                ),

                Customer.email.ilike(
                    pattern,
                    escape='\\'
                )

            )

        )

    return query


# =========================================================
# PAGINATED EMPLOYEE SEARCH ENDPOINT
# =========================================================

@accounts.get(
    '/company/licenses/<int:license_id>/employees'
)
@limiter.limit('120 per minute')
def company_license_employees(license_id):

    actor = company_admin()


    # Verify the license belongs to this company.

    lic = (
        License.query
        .filter_by(
            id=license_id,
            company_id=actor.company_id
        )
        .first_or_404()
    )


    # =====================================================
    # SEARCH PARAMETERS
    # =====================================================

    search = request.args.get(
        'q',
        ''
    ).strip()[:150]

    mode = request.args.get(
        'mode',
        'available'
    )

    if mode not in (
        'available',
        'assigned'
    ):

        abort(400)

    page = max(

        1,

        request.args.get(
            'page',
            1,
            type=int
        )

    )


    # =====================================================
    # CHECK AVAILABLE SEATS
    # =====================================================

    assigned_count = (
        Assignment.query
        .filter_by(
            license_id=lic.id
        )
        .count()
    )

    if mode == 'available' and (

        not lic.active

        or assigned_count >= lic.seat_count

    ):

        response = jsonify({

            'employees': [],

            'pagination': company_license_pagination(
                0,
                1
            )

        })

        response.headers['Cache-Control'] = 'no-store'

        return response


    # =====================================================
    # SEARCH EMPLOYEES
    # =====================================================

    query = company_license_employee_query(

        actor,

        lic,

        mode,

        search

    )


    # =====================================================
    # EMPLOYEE PAGINATION
    # =====================================================

    pagination = company_license_pagination(

        query.count(),

        page

    )

    employees = (
        query
        .order_by(

            func.lower(Customer.name),

            func.lower(Customer.username),

            Customer.id

        )
        .offset(
            pagination['offset']
        )
        .limit(
            COMPANY_LICENSE_PAGE_SIZE
        )
        .all()
    )


    # =====================================================
    # RETURN EMPLOYEE RESULTS
    # =====================================================

    response = jsonify({

        'employees': [

            {

                'id': employee.id,

                'name': employee.name,

                'username': employee.username,

                'email': employee.email,

                'role': employee.role,

                'enabled': employee.enabled,

                'verified': employee.verified

            }

            for employee in employees

        ],

        'pagination': pagination

    })

    response.headers['Cache-Control'] = 'no-store'

    return response


# =========================================================
# COMPANY LICENSE AUTOCOMPLETE
# =========================================================

@accounts.get(
    '/company/licenses/suggestions'
)
@limiter.limit('120 per minute')
def company_license_suggestions():

    actor = company_admin()

    search = request.args.get(
        'q',
        ''
    ).strip()[:150]


    # Require at least two characters for suggestions.

    if len(search) < 2:

        response = jsonify({
            'suggestions': []
        })

        response.headers['Cache-Control'] = 'no-store'

        return response


    # =====================================================
    # SEARCH COMPANY LICENSES
    # =====================================================

    results = (
        db.session.query(
            License,
            Product
        )
        .outerjoin(
            Product,
            Product.slug == License.product
        )
        .filter(

            License.company_id == actor.company_id,

            or_(
                *company_license_search_conditions(
                    search
                )
            )

        )
        .order_by(
            License.id.desc()
        )
        .limit(8)
        .all()
    )


    # =====================================================
    # PREPARE AUTOCOMPLETE RESULTS
    # =====================================================

    suggestions = []

    for lic, product in results:

        name = company_license_product_name(
            lic,
            product
        )

        suggestions.append({

            'value': f'#{lic.id}',

            'label': name,

            'detail': (

                f'License #{lic.id} · '

                f'{lic.kind.title()} · '

                f'{company_license_status(lic).title()}'

            )

        })


    # =====================================================
    # RETURN AUTOCOMPLETE RESULTS
    # =====================================================

    response = jsonify({

        'suggestions': suggestions

    })

    response.headers['Cache-Control'] = 'no-store'

    return response



# =========================================================
# DATABASE MIGRATION
# =========================================================

def migrate_license_audit():

    # PostgreSQL additive migration.
    # Existing licenses and audit records are preserved.

    statements = [

        """
        ALTER TABLE guardian_license
        ADD COLUMN IF NOT EXISTS suspended
        BOOLEAN NOT NULL DEFAULT FALSE
        """,

        """
        ALTER TABLE guardian_license_audit
        ADD COLUMN IF NOT EXISTS actor_type
        VARCHAR(20) NOT NULL DEFAULT 'legacy'
        """,

        """
        ALTER TABLE guardian_license_audit
        ADD COLUMN IF NOT EXISTS actor_id
        VARCHAR(120)
        """,

        """
        ALTER TABLE guardian_license_audit
        ADD COLUMN IF NOT EXISTS actor_name
        VARCHAR(150)
        """,

        """
        ALTER TABLE guardian_license_audit
        ADD COLUMN IF NOT EXISTS before_values JSON
        """,

        """
        ALTER TABLE guardian_license_audit
        ADD COLUMN IF NOT EXISTS after_values JSON
        """,

        """
        ALTER TABLE guardian_license_audit
        ADD COLUMN IF NOT EXISTS reason TEXT
        """,

        """
        ALTER TABLE guardian_license_audit
        ADD COLUMN IF NOT EXISTS external_event_id
        VARCHAR(255)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        ix_guardian_license_audit_history
        ON guardian_license_audit
        (license_id, created DESC, id DESC)
        """

    ]

    try:

        for statement in statements:

            db.session.execute(
                text(statement)
            )

        db.session.commit()

    except Exception:

        db.session.rollback()

        raise