"""Central entitlement foundation. All mutations must use transactional services."""
from datetime import datetime, timezone
from flask import request, render_template, redirect, url_for, abort, g, jsonify
from flask_login import login_required, current_user
from sqlalchemy import or_, and_, case, cast, String
from management import db, admin, Product, limiter
from accounts import Customer, Company, accounts, company_admin, CompanyCode

KINDS = ('subscription','lifetime','complimentary','trial','tester','developer')
def now(): return datetime.now(timezone.utc).replace(tzinfo=None)

class License(db.Model):
    __tablename__ = 'guardian_license'
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.String(32), db.ForeignKey('customer_account.id'), index=True)
    company_id = db.Column(db.String(32), db.ForeignKey('customer_company.id'), index=True)
    product = db.Column(db.String(80), db.ForeignKey('product.slug'), index=True)
    kind = db.Column(db.String(20), nullable=False)
    source = db.Column(db.String(20), nullable=False, default='manual')
    seat_count = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    expires = db.Column(db.DateTime)
    revoked = db.Column(db.Boolean, nullable=False, default=False)
    created = db.Column(db.DateTime, nullable=False, default=now)
    __table_args__ = (
        db.CheckConstraint('(customer_id IS NULL) <> (company_id IS NULL)'),
        db.CheckConstraint('seat_count >= 1 AND (customer_id IS NULL OR seat_count = 1)'),
        db.CheckConstraint("product IS NOT NULL OR (kind = 'developer' AND customer_id IS NOT NULL)"),
        db.CheckConstraint("kind IN ('subscription','lifetime','complimentary','trial','tester','developer')"),
        db.CheckConstraint("source IN ('manual','stripe')"),
    )
    @property
    def active(self): return not self.revoked and (self.expires is None or self.expires > now())

class Assignment(db.Model):
    __tablename__ = 'guardian_license_assignment'
    license_id = db.Column(db.Integer, db.ForeignKey('guardian_license.id'), primary_key=True)
    customer_id = db.Column(db.String(32), db.ForeignKey('customer_account.id'), primary_key=True)
    created = db.Column(db.DateTime, nullable=False, default=now)

class LicenseAudit(db.Model):
    __tablename__ = 'guardian_license_audit'
    id = db.Column(db.Integer, primary_key=True)
    license_id = db.Column(db.Integer, db.ForeignKey('guardian_license.id'), nullable=False, index=True)
    actor = db.Column(db.String(120), nullable=False)
    action = db.Column(db.String(500), nullable=False)
    created = db.Column(db.DateTime, nullable=False, default=now)

def record(lic, actor, action):
    db.session.flush()
    db.session.add(LicenseAudit(license_id=lic.id, actor=actor, action=action))

def entitlements(user):
    if not user or not user.enabled or not user.verified: return []
    assigned = db.session.query(Assignment.license_id).filter_by(customer_id=user.id)
    q = License.query.filter_by(revoked=False).filter(or_(License.expires.is_(None), License.expires > now()))
    if user.company_id:
        q = q.filter(License.company_id == user.company_id, License.id.in_(assigned))
    else: q = q.filter(License.customer_id == user.id)
    return q.all()

def licensed(user, product):
    return any(l.product is None or l.product == product for l in entitlements(user))

def library(user):
    grants = entitlements(user)
    return [p for p in Product.query.order_by(Product.slug).all() if any(l.product is None or l.product == p.slug for l in grants)]

@admin.route('/licenses', methods=['GET', 'POST'])
@login_required
@limiter.limit('30 per minute', methods=['POST'])
def licenses():

    if request.method == 'POST':

        kind = request.form.get('kind')
        product = request.form.get('product') or None
        holder = request.form.get('holder', '')
        seats = request.form.get('seats', 1, type=int)

        if kind not in KINDS or not 1 <= seats <= 100000:
            abort(400)

        if product and not db.session.get(Product, product):
            abort(400)

        customer = None
        company = None

        if holder.startswith('person:'):

            customer = db.session.get(
                Customer,
                holder[7:]
            )

            if not customer or customer.company_id or seats != 1:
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
            kind != 'developer' or not customer
        ):
            abort(400)

        raw = request.form.get('expires', '').strip()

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

        lic = License(
            customer_id=customer.id if customer else None,
            company_id=company.id if company else None,
            product=product,
            kind=kind,
            seat_count=seats,
            expires=expires,
            source='manual'
        )

        db.session.add(lic)

        record(
            lic,
            current_user.username,
            'Created manual license'
        )

        db.session.commit()

        return redirect(url_for('admin.licenses'))

    context = license_search_context()

    return render_template(
        'admin_licenses.html',
        **context,
        stats=license_statistics(),
        products=Product.query.order_by(Product.slug).all(),
        kinds=KINDS
    )

@admin.post('/licenses/<int:lid>/revoke')
@login_required
def revoke_license(lid):
    lic = License.query.filter_by(id=lid).with_for_update().first_or_404()
    if lic.source != 'manual': abort(400)
    if not lic.revoked:
        lic.revoked=True; record(lic,current_user.username,'Revoked license'); db.session.commit()
    return redirect(url_for('admin.licenses'))

@accounts.route('/company/licenses', methods=['GET','POST'])
@limiter.limit('30 per minute', methods=['POST'])
def company_licenses():
    actor=company_admin()
    if request.method == 'POST':
        lic=License.query.filter_by(id=request.form.get('license_id',type=int),company_id=actor.company_id).with_for_update().first_or_404()
        user=Customer.query.filter_by(id=request.form.get('customer_id'),company_id=actor.company_id).with_for_update().first_or_404()
        assignment=db.session.get(Assignment,(lic.id,user.id))
        action=request.form.get('action')
        if action=='remove':
            if assignment: db.session.delete(assignment); record(lic,actor.id,'Removed seat '+user.id)
        elif action=='assign':
            if not lic.active or not user.enabled or not user.verified: abort(400)
            if not assignment:
                if Assignment.query.filter_by(license_id=lic.id).count() >= lic.seat_count: abort(409)
                db.session.add(Assignment(license_id=lic.id,customer_id=user.id)); record(lic,actor.id,'Assigned seat '+user.id)
        else: abort(400)
        db.session.commit(); return redirect(url_for('accounts.company_licenses'))
    licenses=License.query.filter_by(company_id=actor.company_id).all()
    people=Customer.query.filter_by(company_id=actor.company_id).order_by(Customer.name).all()
    assignments={l.id:Assignment.query.filter_by(license_id=l.id).all() for l in licenses}
    return render_template('customer_licenses.html',licenses=licenses,people=people,assignments=assignments)

@admin.get('/licenses/holders/search')
@login_required
@limiter.limit('120 per minute')
def search_license_holders():

    search = request.args.get('q', '').strip()[:150]

    def respond(results):
        response = jsonify(results)
        response.headers['Cache-Control'] = 'no-store, private'
        return response

    if len(search) < 2:
        return respond([])

    escaped = (
        search.replace('\\', '\\\\')
              .replace('%', '\\%')
              .replace('_', '\\_')
    )

    pattern = f'%{escaped}%'

    # Search personal accounts.

    people = (
        Customer.query
        .filter(Customer.company_id.is_(None))
        .filter(
            or_(
                Customer.name.ilike(pattern, escape='\\'),
                Customer.username.ilike(pattern, escape='\\'),
                Customer.email.ilike(pattern, escape='\\')
            )
        )
        .order_by(Customer.name, Customer.id)
        .limit(10)
        .all()
    )

    # Search company accounts.

    companies = (
        db.session.query(Company, CompanyCode.code)
        .outerjoin(
            CompanyCode,
            CompanyCode.company_id == Company.id
        )
        .filter(
            or_(
                Company.name.ilike(pattern, escape='\\'),
                CompanyCode.code.ilike(pattern, escape='\\')
            )
        )
        .order_by(Company.name, Company.id)
        .limit(10)
        .all()
    )

    results = []
    term = search.casefold()

    # Build personal account results.

    for person in people:

        if not person.enabled:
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
            'detail': f'@{person.username} · {person.email}',
            'status': status,
            '_exact': exact
        })

    # Build company account results.

    for company, code in companies:

        exact = (
            company.name.casefold() == term
            or code == search
        )

        results.append({
            'value': f'company:{company.id}',
            'type': 'Company',
            'name': company.name,
            'detail': (
                f'Company ID: {code}'
                if code else 'Company account'
            ),
            'status': '',
            '_exact': exact
        })

    # Prioritize exact matches.

    results.sort(
        key=lambda item: (
            not item['_exact'],
            item['name'].casefold(),
            item['value']
        )
    )

    results = results[:10]

    # Remove internal sorting metadata.

    for item in results:
        item.pop('_exact', None)

    return respond(results)

def license_statistics():

    current_time = now()

    active_condition = and_(
        License.revoked.is_(False),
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

        'expired': License.query.filter(
            License.revoked.is_(False),
            License.expires.isnot(None),
            License.expires <= current_time
        ).count()
    }

def license_search_context():

    search = request.args.get('q', '').strip()[:150]
    status = request.args.get('status', '').strip()
    product = request.args.get('product', '').strip()
    kind = request.args.get('kind', '').strip()

    page = request.args.get('page', 1, type=int)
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

    # Search the entire license database.

    if search:

        escaped = (
            search.replace('\\', '\\\\')
                  .replace('%', '\\%')
                  .replace('_', '\\_')
        )

        pattern = f'%{escaped}%'

        conditions = [

            Customer.name.ilike(pattern, escape='\\'),

            Customer.username.ilike(pattern, escape='\\'),

            Customer.email.ilike(pattern, escape='\\'),

            Company.name.ilike(pattern, escape='\\'),

            CompanyCode.code.ilike(pattern, escape='\\'),

            Product.slug.ilike(pattern, escape='\\'),

            Product.data['name'].as_string().ilike(
                pattern,
                escape='\\'
            ),

            License.kind.ilike(pattern, escape='\\'),

            License.source.ilike(pattern, escape='\\')
        ]

        # Allow searching by license ID, including #123.

        license_number = search.removeprefix('#')

        if license_number.isascii() and license_number.isdigit():

            if len(license_number) <= 10:

                numeric_id = int(license_number)

                if numeric_id <= 2147483647:

                    conditions.append(
                        License.id == numeric_id
                    )

        if search.casefold() == 'all products':

            conditions.append(
                License.product.is_(None)
            )

        query = query.filter(or_(*conditions))

    # Filter by license status.

    if status == 'active':

        query = query.filter(
            License.revoked.is_(False),
            or_(
                License.expires.is_(None),
                License.expires > current_time
            )
        )

    elif status == 'expired':

        query = query.filter(
            License.revoked.is_(False),
            License.expires.isnot(None),
            License.expires <= current_time
        )

    elif status == 'revoked':

        query = query.filter(
            License.revoked.is_(True)
        )

    # Filter by product.

    if product == '__all_products__':

        query = query.filter(
            License.product.is_(None)
        )

    elif product:

        query = query.filter(
            License.product == product
        )

    # Filter by license type.

    if kind in KINDS:

        query = query.filter(
            License.kind == kind
        )

    # Always display newest licenses first.

    query = query.order_by(
        License.created.desc(),
        License.id.desc()
    )

    pagination = query.paginate(
        page=page,
        per_page=10,
        error_out=False
    )

    # Handle a page that no longer exists.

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

    response = jsonify({

        'html': html,

        'total': pagination.total,

        'page': pagination.page,

        'pages': pagination.pages,

        'per_page': pagination.per_page

    })

    response.headers['Cache-Control'] = 'no-store, private'

    return response