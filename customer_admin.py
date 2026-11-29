from flask import (
    abort,
    request,
    render_template,
    redirect,
    url_for,
    flash,
    jsonify
)

from flask_login import current_user, login_required

from sqlalchemy import or_, and_, func, literal

from management import db, admin, limiter

from accounts import (
    Customer,
    Company,
    CompanyCode,
    CompanyAudit,
    CustomerSession,
    CustomerToken,
    now
)


# =========================================================
# Database models
# =========================================================

class GuardianSuspension(db.Model):

    __tablename__ = 'guardian_customer_suspension'

    target_type = db.Column(
        db.String(20),
        primary_key=True
    )

    target_id = db.Column(
        db.String(32),
        primary_key=True
    )

    reason = db.Column(
        db.Text,
        nullable=False
    )

    actor_id = db.Column(
        db.String(64),
        nullable=False
    )

    created = db.Column(
        db.DateTime,
        default=now,
        nullable=False
    )

    __table_args__ = (
        db.CheckConstraint(
            "target_type IN ('customer', 'company')"
        ),
    )


class GuardianCustomerAudit(db.Model):

    __tablename__ = 'guardian_customer_audit'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    target_type = db.Column(
        db.String(20),
        nullable=False
    )

    target_id = db.Column(
        db.String(32),
        nullable=False
    )

    actor_id = db.Column(
        db.String(64),
        nullable=False
    )

    actor_name = db.Column(
        db.String(150),
        nullable=False
    )

    action = db.Column(
        db.String(50),
        nullable=False
    )

    reason = db.Column(
        db.Text,
        nullable=False
    )

    details = db.Column(
        db.JSON,
        nullable=False,
        default=dict
    )

    created = db.Column(
        db.DateTime,
        default=now,
        nullable=False
    )

    __table_args__ = (
        db.Index(
            'ix_guardian_customer_audit_target',
            'target_type',
            'target_id',
            'created'
        ),
    )


# =========================================================
# Suspension checks
# =========================================================

def get_suspension(target_type, target_id):

    return db.session.get(
        GuardianSuspension,
        (target_type, target_id),
        populate_existing=True
    )


def is_guardian_suspended(user):

    if user is None:
        return True

    conditions = [
        db.and_(
            GuardianSuspension.target_type == 'customer',
            GuardianSuspension.target_id == user.id
        )
    ]

    if user.company_id:

        conditions.append(
            db.and_(
                GuardianSuspension.target_type == 'company',
                GuardianSuspension.target_id == user.company_id
            )
        )

    return (
        GuardianSuspension.query
        .filter(or_(*conditions))
        .first()
        is not None
    )


def account_available(user, require_verified=True):

    if not user:
        return False

    if not user.enabled:
        return False

    if require_verified and not user.verified:
        return False

    if is_guardian_suspended(user):
        return False

    return True


# =========================================================
# Administrative audit
# =========================================================

def record_customer_action(
    target_type,
    target_id,
    action,
    reason,
    details=None
):

    reason = reason.strip()

    if not reason or len(reason) > 2000:
        raise ValueError(
            'A reason between 1 and 2000 characters is required.'
        )

    entry = GuardianCustomerAudit(
        target_type=target_type,
        target_id=target_id,
        actor_id=str(current_user.get_id()),
        actor_name=current_user.username,
        action=action,
        reason=reason,
        details=details or {}
    )

    db.session.add(entry)

    return entry


# =========================================================
# Target locking
# =========================================================

def lock_target(target_type, target_id):

    if target_type == 'customer':

        target = Customer.query.filter_by(
            id=target_id
        ).populate_existing().with_for_update().first()

    elif target_type == 'company':

        target = Company.query.filter_by(
            id=target_id
        ).populate_existing().with_for_update().first()

    else:
        abort(404)

    if target is None:
        abort(404)

    return target


def target_customer_ids(target_type, target):

    if target_type == 'customer':
        return [target.id]

    employees = Customer.query.filter_by(
        company_id=target.id
    ).order_by(
        Customer.id
    ).with_for_update().all()

    return [
        employee.id
        for employee in employees
    ]


# =========================================================
# Session revocation
# =========================================================

def revoke_target_sessions(
    customer_ids,
    reason='Guardian administrative security action'
):

    from account_security import (
        CustomerLoginChallenge
    )

    from application_security import (
        revoke_application_access
    )

    if not customer_ids:

        return {
            'sessions': 0,
            'challenges': 0,
            'application_sessions': 0,
            'application_authorizations': 0
        }

    sessions = CustomerSession.query.filter(
        CustomerSession.customer_id.in_(
            customer_ids
        )
    ).delete(
        synchronize_session=False
    )

    challenges = CustomerLoginChallenge.query.filter(
        CustomerLoginChallenge.customer_id.in_(
            customer_ids
        )
    ).delete(
        synchronize_session=False
    )

    application_access = revoke_application_access(
        customer_ids,
        reason=reason
    )

    return {
        'sessions': sessions,
        'challenges': challenges,
        **application_access
    }

# =========================================================
# Guardian administrative actions
# =========================================================

def suspend_target(target_type, target_id, reason):

    reason = reason.strip()

    if not reason or len(reason) > 2000:
        raise ValueError('A valid suspension reason is required.')

    target = lock_target(target_type, target_id)

    existing = get_suspension(
        target_type,
        target_id
    )

    if existing:
        raise ValueError('This account is already suspended.')

    customer_ids = target_customer_ids(
        target_type,
        target
    )

    suspension = GuardianSuspension(
        target_type=target_type,
        target_id=target_id,
        reason=reason,
        actor_id=str(current_user.get_id())
    )

    db.session.add(suspension)

    revoked = revoke_target_sessions(
        customer_ids,
        reason='Account suspended by Guardian'
    )

    record_customer_action(
        target_type,
        target_id,
        'suspended',
        reason,
        {
            'affected_customers': len(customer_ids),
            **revoked
        }
    )

    return revoked


def reinstate_target(target_type, target_id, reason):

    target = lock_target(target_type, target_id)

    suspension = get_suspension(
        target_type,
        target_id
    )

    if suspension is None:
        raise ValueError('This account is not suspended.')

    record_customer_action(
        target_type,
        target_id,
        'reinstated',
        reason,
        {
            'previous_suspension_reason': suspension.reason
        }
    )

    db.session.delete(suspension)


def revoke_target_access(target_type, target_id, reason):

    target = lock_target(target_type, target_id)

    customer_ids = target_customer_ids(
        target_type,
        target
    )

    revoked = revoke_target_sessions(
        customer_ids,
        reason='Sessions revoked by Guardian'
    )

    record_customer_action(
        target_type,
        target_id,
        'sessions_revoked',
        reason,
        revoked
    )

    return revoked


def add_customer_note(target_type, target_id, note):

    lock_target(target_type, target_id)

    record_customer_action(
        target_type,
        target_id,
        'note',
        note
    )

# =========================================================
# CUSTOMER STATUS HELPERS
# =========================================================

def customer_status(user):

    if get_suspension('customer', user.id):
        return 'Guardian suspended'

    if user.company_id and get_suspension(
        'company',
        user.company_id
    ):
        return 'Company suspended'

    if not user.enabled:
        return 'Disabled'

    if not user.verified:
        return 'Pending verification'

    return 'Active'


def company_status(company):

    if get_suspension('company', company.id):
        return 'Guardian suspended'

    return 'Active'


def customer_search_pattern(value):

    escaped = (
        value.replace('\\', '\\\\')
             .replace('%', '\\%')
             .replace('_', '\\_')
    )

    return f'%{escaped}%'


def private_response(data):

    response = jsonify(data)

    response.headers['Cache-Control'] = (
        'no-store, private'
    )

    return response


# =========================================================
# CUSTOMER STATISTICS
# =========================================================

def customer_statistics():

    return {

        'personal': Customer.query.filter(
            Customer.company_id.is_(None)
        ).count(),

        'companies': Company.query.count(),

        'employees': Customer.query.filter(
            Customer.company_id.isnot(None)
        ).count(),

        'suspended': GuardianSuspension.query.count(),

        'pending': Customer.query.filter_by(
            verified=False
        ).count(),

        'sessions': CustomerSession.query.filter(
            CustomerSession.expires > now()
        ).count()

    }


# =========================================================
# CUSTOMER SEARCH
# =========================================================

def customer_search_context():

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    account_type = request.args.get(
        'type', ''
    ).strip()

    status = request.args.get(
        'status', ''
    ).strip()

    page = max(
        1,
        min(
            request.args.get('page', 1, type=int),
            1000000
        )
    )

    direct_suspension = (
        db.session.query(
            GuardianSuspension.target_id
        )
        .filter(
            GuardianSuspension.target_type == 'customer',
            GuardianSuspension.target_id == Customer.id
        )
        .exists()
    )

    company_suspension = (
        db.session.query(
            GuardianSuspension.target_id
        )
        .filter(
            GuardianSuspension.target_type == 'company',
            GuardianSuspension.target_id == Customer.company_id
        )
        .exists()
    )

    suspended_customer = or_(
        direct_suspension,
        company_suspension
    )

    suspended_company = (
        db.session.query(
            GuardianSuspension.target_id
        )
        .filter(
            GuardianSuspension.target_type == 'company',
            GuardianSuspension.target_id == Company.id
        )
        .exists()
    )

    people = (
        db.session.query(
            Customer.id.label('target_id'),
            Customer.name.label('name'),
            literal('customer').label('target_type')
        )
        .outerjoin(
            Company,
            Company.id == Customer.company_id
        )
        .outerjoin(
            CompanyCode,
            CompanyCode.company_id == Company.id
        )
    )

    companies = (
        db.session.query(
            Company.id.label('target_id'),
            Company.name.label('name'),
            literal('company').label('target_type')
        )
        .outerjoin(
            CompanyCode,
            CompanyCode.company_id == Company.id
        )
    )

    if search:

        pattern = customer_search_pattern(search)

        people = people.filter(

            or_(

                Customer.name.ilike(
                    pattern, escape='\\'
                ),

                Customer.username.ilike(
                    pattern, escape='\\'
                ),

                Customer.email.ilike(
                    pattern, escape='\\'
                ),

                Customer.id.ilike(
                    pattern, escape='\\'
                ),

                Company.name.ilike(
                    pattern, escape='\\'
                ),

                CompanyCode.code.ilike(
                    pattern, escape='\\'
                )

            )

        )

        companies = companies.filter(

            or_(

                Company.name.ilike(
                    pattern, escape='\\'
                ),

                CompanyCode.code.ilike(
                    pattern, escape='\\'
                ),

                Company.id.ilike(
                    pattern, escape='\\'
                )

            )

        )

    if account_type == 'personal':

        people = people.filter(
            Customer.company_id.is_(None)
        )

        companies = companies.filter(db.false())

    elif account_type == 'employee':

        people = people.filter(
            Customer.company_id.isnot(None)
        )

        companies = companies.filter(db.false())

    elif account_type == 'company':

        people = people.filter(db.false())

    if status == 'suspended':

        people = people.filter(
            suspended_customer
        )

        companies = companies.filter(
            suspended_company
        )

    elif status == 'active':

        people = people.filter(
            Customer.enabled.is_(True),
            Customer.verified.is_(True),
            ~suspended_customer
        )

        companies = companies.filter(
            ~suspended_company
        )

    elif status == 'disabled':

        people = people.filter(
            Customer.enabled.is_(False),
            ~suspended_customer
        )

        companies = companies.filter(db.false())

    elif status == 'pending':

        people = people.filter(
            Customer.enabled.is_(True),
            Customer.verified.is_(False),
            ~suspended_customer
        )

        companies = companies.filter(db.false())

    combined = people.union_all(
        companies
    ).subquery()

    query = db.session.query(combined)

    total = query.count()

    per_page = 20

    pages = max(
        1,
        (total + per_page - 1) // per_page
    )

    page = min(page, pages)

    matches = (
        query
        .order_by(
            func.lower(combined.c.name),
            combined.c.target_type,
            combined.c.target_id
        )
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    rows = []

    for match in matches:

        if match.target_type == 'customer':

            user = db.session.get(
                Customer,
                match.target_id
            )

            if not user:
                continue

            company = (
                db.session.get(
                    Company,
                    user.company_id
                )
                if user.company_id else None
            )

            rows.append({

                'id': user.id,

                'name': user.name,

                'target_type': 'customer',

                'type': (
                    'Employee'
                    if user.company_id
                    else 'Personal'
                ),

                'detail': user.email,

                'username': user.username,

                'company': (
                    company.name if company else None
                ),

                'status': customer_status(user)

            })

        else:

            company = db.session.get(
                Company,
                match.target_id
            )

            if not company:
                continue

            code = db.session.get(
                CompanyCode,
                company.id
            )

            employees = Customer.query.filter_by(
                company_id=company.id
            ).count()

            rows.append({

                'id': company.id,

                'name': company.name,

                'target_type': 'company',

                'type': 'Company',

                'detail': (
                    f'Company ID: {code.code}'
                    if code else 'Company account'
                ),

                'username': None,

                'company': (
                    f'{employees:,} employees'
                ),

                'status': company_status(company)

            })

    return {

        'rows': rows,

        'search': search,

        'type_filter': account_type,

        'status_filter': status,

        'page': page,

        'pages': pages,

        'total': total,

        'per_page': per_page

    }


# =========================================================
# CUSTOMER DIRECTORY
# =========================================================

@admin.get('/customers')
@login_required
def customers():

    return render_template(

        'admin_customers.html',

        **customer_search_context(),

        stats=customer_statistics()

    )


# =========================================================
# LIVE CUSTOMER SEARCH
# =========================================================

@admin.get('/customers/search')
@login_required
@limiter.limit('120 per minute')
def search_customers():

    context = customer_search_context()

    return private_response({

        'html': render_template(
            'admin_customer_results.html',
            **context
        ),

        'total': context['total'],

        'page': context['page'],

        'pages': context['pages']

    })


# =========================================================
# ADMINISTRATIVE AUDIT HISTORY
# =========================================================

def customer_audit_history(target_type, target_id):

    query = GuardianCustomerAudit.query.filter_by(

        target_type=target_type,

        target_id=target_id

    )

    search = request.args.get(
        'audit_q', ''
    ).strip()[:150]

    if search:

        pattern = customer_search_pattern(search)

        query = query.filter(

            or_(

                GuardianCustomerAudit.actor_name.ilike(
                    pattern, escape='\\'
                ),

                GuardianCustomerAudit.action.ilike(
                    pattern, escape='\\'
                ),

                GuardianCustomerAudit.reason.ilike(
                    pattern, escape='\\'
                )

            )

        )

    page = max(
        1,
        min(
            request.args.get(
                'audit_page', 1, type=int
            ),
            1000000
        )
    )

    query = query.order_by(
        GuardianCustomerAudit.created.desc(),
        GuardianCustomerAudit.id.desc()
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

    return history


# =========================================================
# CENTRAL ADMINISTRATIVE ACTION HANDLER
# =========================================================

def handle_customer_action(target_type, target_id):

    action = request.form.get('action', '')

    reason = request.form.get(
        'reason', ''
    ).strip()

    if not reason or len(reason) > 2000:

        flash(
            'A reason or note of 1–2000 characters is required.',
            'error'
        )

        return

    try:

        if action == 'suspend':

            suspend_target(
                target_type,
                target_id,
                reason
            )

            message = 'Account suspended.'

        elif action == 'reinstate':

            reinstate_target(
                target_type,
                target_id,
                reason
            )

            message = 'Guardian suspension removed.'

        elif action == 'revoke_sessions':

            result = revoke_target_access(
                target_type,
                target_id,
                reason
            )

            message = (
                f"{result['sessions']} sessions and "
                f"{result['challenges']} login challenges revoked."
            )

        elif action == 'note':

            add_customer_note(
                target_type,
                target_id,
                reason
            )

            message = 'Administrative note added.'

        else:

            raise ValueError(
                'Invalid administrative action.'
            )

        db.session.commit()

        flash(message, 'success')

    except ValueError as exc:

        db.session.rollback()

        flash(str(exc), 'error')


# =========================================================
# INDIVIDUAL CUSTOMER DETAILS
# =========================================================

@admin.route(
    '/customers/person/<customer_id>',
    methods=['GET', 'POST']
)
@login_required
@limiter.limit('30 per minute', methods=['POST'])
def customer_detail(customer_id):

    from licensing import License, Assignment
    from account_security import has_2fa

    user = db.get_or_404(
        Customer,
        customer_id
    )

    if request.method == 'POST':

        handle_customer_action(
            'customer',
            user.id
        )

        return redirect(
            url_for(
                'admin.customer_detail',
                customer_id=user.id
            )
        )

    company = (
        db.session.get(
            Company,
            user.company_id
        )
        if user.company_id else None
    )

    suspension = get_suspension(
        'customer',
        user.id
    )

    inherited_suspension = (

        get_suspension(
            'company',
            user.company_id
        )

        if user.company_id else None

    )

    if user.company_id:

        licenses = (

            License.query

            .join(
                Assignment,
                Assignment.license_id == License.id
            )

            .filter(
                Assignment.customer_id == user.id,
                License.company_id == user.company_id
            )

            .order_by(
                License.created.desc()
            )

            .all()

        )

    else:

        licenses = (

            License.query

            .filter_by(
                customer_id=user.id
            )

            .order_by(
                License.created.desc()
            )

            .all()

        )

    active_sessions = (

        CustomerSession.query

        .filter(
            CustomerSession.customer_id == user.id,
            CustomerSession.expires > now()
        )

        .order_by(
            CustomerSession.expires.desc()
        )

        .all()

    )

    return render_template(

        'admin_customer_detail.html',

        user=user,

        company=company,

        suspension=suspension,

        inherited_suspension=inherited_suspension,

        status=customer_status(user),

        licenses=licenses,

        active_sessions=active_sessions,

        two_factor_enabled=has_2fa(user.id),

        history=customer_audit_history(
            'customer',
            user.id
        ),

        audit_q=request.args.get(
            'audit_q', ''
        ).strip()[:150]

    )


# =========================================================
# COMPANY DETAILS
# =========================================================

@admin.route(
    '/customers/company/<company_id>',
    methods=['GET', 'POST']
)
@login_required
@limiter.limit('30 per minute', methods=['POST'])
def company_detail(company_id):

    from licensing import License, Assignment

    company = db.get_or_404(
        Company,
        company_id
    )

    if request.method == 'POST':

        handle_customer_action(
            'company',
            company.id
        )

        return redirect(
            url_for(
                'admin.company_detail',
                company_id=company.id
            )
        )

    code = db.session.get(
        CompanyCode,
        company.id
    )

    suspension = get_suspension(
        'company',
        company.id
    )

    employees = (

        Customer.query

        .filter_by(
            company_id=company.id
        )

        .order_by(
            func.lower(Customer.name),
            Customer.id
        )

        .all()

    )

    employee_statuses = {

        employee.id: customer_status(employee)

        for employee in employees

    }

    licenses = (

        License.query

        .filter_by(
            company_id=company.id
        )

        .order_by(
            License.created.desc()
        )

        .all()

    )

    assignments = {}

    for lic in licenses:

        assignments[lic.id] = (

            Assignment.query

            .filter_by(
                license_id=lic.id
            )

            .count()

        )

    active_licenses = [
        lic for lic in licenses
        if lic.active
    ]

    active_sessions = (

        CustomerSession.query

        .join(
            Customer,
            Customer.id == CustomerSession.customer_id
        )

        .filter(
            Customer.company_id == company.id,
            CustomerSession.expires > now()
        )

        .count()

    )

    stats = {

        'employees': len(employees),

        'active_employees': sum(
            status == 'Active'
            for status in employee_statuses.values()
        ),

        'licenses': len(licenses),

        'active_licenses': len(active_licenses),

        'seats': sum(
            lic.seat_count
            for lic in active_licenses
        ),

        'assigned_seats': sum(
            assignments[lic.id]
            for lic in active_licenses
        ),

        'sessions': active_sessions

    }

    company_activity = (

        CompanyAudit.query

        .filter_by(
            company_id=company.id
        )

        .order_by(
            CompanyAudit.created.desc(),
            CompanyAudit.id.desc()
        )

        .limit(50)

        .all()

    )

    return render_template(

        'admin_company_detail.html',

        company=company,

        code=code,

        suspension=suspension,

        status=company_status(company),

        employees=employees,

        employee_statuses=employee_statuses,

        licenses=licenses,

        assignments=assignments,

        stats=stats,

        company_activity=company_activity,

        history=customer_audit_history(
            'company',
            company.id
        ),

        audit_q=request.args.get(
            'audit_q', ''
        ).strip()[:150]

    )

# =========================================================
# CUSTOMER AUTOCOMPLETE
# =========================================================

@admin.get('/customers/suggestions')
@login_required
@limiter.limit('120 per minute')
def customer_suggestions():

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    if len(search) < 2:

        return private_response({
            'suggestions': [],
            'total': 0
        })

    context = customer_search_context()

    suggestions = []

    for row in context['rows'][:8]:

        if row['target_type'] == 'company':

            detail_url = url_for(
                'admin.company_detail',
                company_id=row['id']
            )

        else:

            detail_url = url_for(
                'admin.customer_detail',
                customer_id=row['id']
            )

        suggestions.append({

            'id': row['id'],

            'name': row['name'],

            'type': row['type'],

            'target_type': row['target_type'],

            'detail': row['detail'],

            'username': row['username'],

            'company': row['company'],

            'status': row['status'],

            'url': detail_url

        })

    return private_response({

        'suggestions': suggestions,

        'total': context['total']

    })