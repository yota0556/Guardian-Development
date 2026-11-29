"""
Guardian Development
Customer and Company Application Management
"""

from flask import (
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for
)

from sqlalchemy import or_

from management import db, limiter

from accounts import (
    accounts,
    Customer,
    CustomerSession,
    account_available,
    company_admin,
    employee_target,
    digest,
    log_company
)

from application_licensing import (
    ApplicationDevice,
    ApplicationSession,
    now
)


PAGE_SIZES = (10, 25, 50, 100)


# =========================================================
# ACCOUNT PERMISSIONS
# =========================================================

def application_customer():

    if not g.customer:
        abort(403)

    return g.customer


def lock_application_customer():

    user = application_customer()

    user = (
        Customer.query
        .filter_by(id=user.id)
        .populate_existing()
        .with_for_update()
        .first()
    )

    if not user or not account_available(user):
        abort(403)

    raw = session.get('customer_session')

    if not raw:
        abort(403)

    active_session = (
        CustomerSession.query
        .filter_by(
            id=digest(raw),
            customer_id=user.id
        )
        .populate_existing()
        .first()
    )

    if (
        not active_session
        or active_session.expires <= now()
    ):
        abort(403)

    g.customer = user

    return user


def can_manage_application_customer(actor, target):

    if actor.id == target.id:
        return True

    if not actor.company_id:
        return False

    if actor.company_id != target.company_id:
        return False

    if target.role == 'owner':
        return False

    if actor.role == 'owner':
        return True

    return (
        actor.role == 'admin'
        and target.role == 'member'
    )


# =========================================================
# SEARCH FILTERS
# =========================================================

def application_customer_filters():

    tab = request.args.get('tab', 'sessions')

    if tab not in ('sessions', 'devices'):
        tab = 'sessions'

    status = request.args.get('status', 'all')

    allowed_statuses = (
        ('all', 'active', 'revoked', 'expired')
        if tab == 'sessions'
        else ('all', 'enabled', 'disabled')
    )

    if status not in allowed_statuses:
        status = 'all'

    per_page = request.args.get(
        'per_page',
        25,
        type=int
    )

    if per_page not in PAGE_SIZES:
        per_page = 25

    return {
        'tab': tab,
        'status': status,
        'search': request.args.get(
            'q', ''
        ).strip()[:150],
        'page': max(
            1,
            request.args.get('page', 1, type=int)
        ),
        'per_page': per_page
    }


def search_pattern(value):

    value = (
        value
        .replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )

    return f'%{value}%'


# =========================================================
# ACCOUNT SCOPING
# =========================================================

def scoped_customers(actor, company_scope=False):

    query = Customer.query

    if company_scope:

        if (
            not actor.company_id
            or actor.role not in ('owner', 'admin')
        ):
            abort(403)

        return query.filter(
            Customer.company_id == actor.company_id
        )

    return query.filter(
        Customer.id == actor.id
    )


# =========================================================
# SESSION QUERY
# =========================================================

def customer_application_session_query(
    actor,
    filters,
    company_scope=False
):

    customer_ids = scoped_customers(
        actor,
        company_scope
    ).with_entities(Customer.id)

    query = (
        db.session.query(
            ApplicationSession,
            ApplicationDevice,
            Customer
        )
        .join(
            ApplicationDevice,
            ApplicationDevice.id ==
            ApplicationSession.device_id
        )
        .join(
            Customer,
            Customer.id ==
            ApplicationSession.customer_id
        )
        .filter(
            ApplicationSession.customer_id.in_(
                customer_ids
            ),
            ApplicationDevice.customer_id ==
            ApplicationSession.customer_id
        )
    )

    if filters['search']:

        pattern = search_pattern(
            filters['search']
        )

        conditions = [
            ApplicationDevice.name.ilike(
                pattern, escape='\\'
            ),
            ApplicationDevice.platform.ilike(
                pattern, escape='\\'
            ),
            ApplicationSession.product.ilike(
                pattern, escape='\\'
            ),
            ApplicationSession.application_version.ilike(
                pattern, escape='\\'
            )
        ]

        if company_scope:

            conditions.extend([
                Customer.name.ilike(
                    pattern, escape='\\'
                ),
                Customer.username.ilike(
                    pattern, escape='\\'
                )
            ])

        query = query.filter(
            or_(*conditions)
        )

    timestamp = now()

    if filters['status'] == 'active':

        query = query.filter(
            ApplicationSession.revoked.is_(False),
            ApplicationSession.expires > timestamp
        )

    elif filters['status'] == 'revoked':

        query = query.filter(
            ApplicationSession.revoked.is_(True)
        )

    elif filters['status'] == 'expired':

        query = query.filter(
            ApplicationSession.revoked.is_(False),
            ApplicationSession.expires <= timestamp
        )

    return query.order_by(
        ApplicationSession.last_heartbeat.desc().nullslast(),
        ApplicationSession.created.desc(),
        ApplicationSession.id
    )


# =========================================================
# DEVICE QUERY
# =========================================================

def customer_application_device_query(
    actor,
    filters,
    company_scope=False
):

    customer_ids = scoped_customers(
        actor,
        company_scope
    ).with_entities(Customer.id)

    query = (
        db.session.query(
            ApplicationDevice,
            Customer
        )
        .join(
            Customer,
            Customer.id == ApplicationDevice.customer_id
        )
        .filter(
            ApplicationDevice.customer_id.in_(
                customer_ids
            )
        )
    )

    if filters['search']:

        pattern = search_pattern(
            filters['search']
        )

        conditions = [
            ApplicationDevice.name.ilike(
                pattern, escape='\\'
            ),
            ApplicationDevice.platform.ilike(
                pattern, escape='\\'
            )
        ]

        if company_scope:

            conditions.extend([
                Customer.name.ilike(
                    pattern, escape='\\'
                ),
                Customer.username.ilike(
                    pattern, escape='\\'
                )
            ])

        query = query.filter(
            or_(*conditions)
        )

    if filters['status'] == 'enabled':

        query = query.filter(
            ApplicationDevice.enabled.is_(True)
        )

    elif filters['status'] == 'disabled':

        query = query.filter(
            ApplicationDevice.enabled.is_(False)
        )

    return query.order_by(
        ApplicationDevice.last_seen.desc(),
        ApplicationDevice.id
    )


# =========================================================
# DASHBOARD STATISTICS
# =========================================================

def customer_application_statistics(
    actor,
    company_scope=False
):

    customer_ids = scoped_customers(
        actor,
        company_scope
    ).with_entities(Customer.id)

    devices = ApplicationDevice.query.filter(
        ApplicationDevice.customer_id.in_(
            customer_ids
        )
    )

    active_sessions = ApplicationSession.query.filter(
        ApplicationSession.customer_id.in_(
            customer_ids
        ),
        ApplicationSession.revoked.is_(False),
        ApplicationSession.expires > now()
    )

    return {
        'devices': devices.count(),

        'disabled_devices': devices.filter(
            ApplicationDevice.enabled.is_(False)
        ).count(),

        'active_sessions': active_sessions.count(),

        'applications': (
            active_sessions
            .with_entities(ApplicationSession.product)
            .distinct()
            .count()
        )
    }


# =========================================================
# RENDER APPLICATION MANAGEMENT
# =========================================================

def render_application_management(
    actor,
    company_scope=False
):

    filters = application_customer_filters()

    if filters['tab'] == 'sessions':

        query = customer_application_session_query(
            actor,
            filters,
            company_scope
        )

    else:

        query = customer_application_device_query(
            actor,
            filters,
            company_scope
        )

    pagination = query.paginate(
        page=filters['page'],
        per_page=filters['per_page'],
        error_out=False
    )

    device_session_counts = {}

    if filters['tab'] == 'devices':

        device_ids = [
            row[0].id
            for row in pagination.items
        ]

        if device_ids:

            counts = (
                db.session.query(
                    ApplicationSession.device_id,
                    db.func.count(ApplicationSession.id)
                )
                .filter(
                    ApplicationSession.device_id.in_(
                        device_ids
                    ),
                    ApplicationSession.revoked.is_(False),
                    ApplicationSession.expires > now()
                )
                .group_by(ApplicationSession.device_id)
                .all()
            )

            device_session_counts = dict(counts)

    manageable_customers = set()

    for row in pagination.items:

        target = row[-1]

        if can_manage_application_customer(
            actor,
            target
        ):

            manageable_customers.add(target.id)

    return render_template(
        'customer_applications.html',

        actor=actor,

        company_scope=company_scope,

        filters=filters,

        stats=customer_application_statistics(
            actor,
            company_scope
        ),

        pagination=pagination,

        page_sizes=PAGE_SIZES,

        device_session_counts=device_session_counts,

        manageable_customers=manageable_customers,

        timestamp=now(),

        page_endpoint=(
            'accounts.company_applications'
            if company_scope
            else 'accounts.application_devices'
        ),

        suggestions_endpoint=(
            'accounts.company_application_suggestions'
            if company_scope
            else 'accounts.customer_application_suggestions'
        ),

        action_endpoint=(
            'accounts.company_application_action'
            if company_scope
            else 'accounts.customer_application_action'
        )
    )


# =========================================================
# PERSONAL DASHBOARD
# =========================================================

@accounts.get('/applications')
def application_devices():

    if not g.customer:

        return redirect(
            url_for('accounts.signin')
        )

    return render_application_management(
        g.customer
    )


# =========================================================
# COMPANY DASHBOARD
# =========================================================

@accounts.get('/company/applications')
def company_applications():

    actor = company_admin()

    return render_application_management(
        actor,
        company_scope=True
    )


# =========================================================
# AUTOCOMPLETE
# =========================================================

def application_suggestion_response(
    actor,
    company_scope=False
):

    filters = application_customer_filters()

    search = filters['search'].casefold()

    suggestions = []

    seen = set()

    def add(value, category, description=''):

        if not value:
            return

        if search not in value.casefold():
            return

        key = (
            value.casefold(),
            category
        )

        if key in seen:
            return

        seen.add(key)

        suggestions.append({
            'value': value,
            'category': category,
            'description': description
        })

    if len(search) >= 2:

        if filters['tab'] == 'sessions':

            rows = customer_application_session_query(
                actor,
                filters,
                company_scope
            ).limit(100).all()

            for application, device, customer in rows:

                add(
                    application.product,
                    'Application'
                )

                add(
                    application.application_version,
                    'Version',
                    application.product
                )

                add(
                    device.name,
                    'Device',
                    device.platform
                )

                add(
                    device.platform,
                    'Operating system'
                )

                if company_scope:

                    add(
                        customer.name,
                        'Employee',
                        customer.username
                    )

                    add(
                        customer.username,
                        'Username',
                        customer.name
                    )

        else:

            rows = customer_application_device_query(
                actor,
                filters,
                company_scope
            ).limit(100).all()

            for device, customer in rows:

                add(
                    device.name,
                    'Device',
                    device.platform
                )

                add(
                    device.platform,
                    'Operating system'
                )

                if company_scope:

                    add(
                        customer.name,
                        'Employee',
                        customer.username
                    )

                    add(
                        customer.username,
                        'Username',
                        customer.name
                    )

    suggestions.sort(
        key=lambda item: (
            not item['value'].casefold().startswith(
                search
            ),
            item['value'].casefold(),
            item['category']
        )
    )

    response = jsonify({
        'suggestions': suggestions[:12]
    })

    response.headers['Cache-Control'] = 'no-store'

    return response


@accounts.get('/applications/suggestions')
@limiter.limit('120 per minute')
def customer_application_suggestions():

    return application_suggestion_response(
        application_customer()
    )


@accounts.get('/company/applications/suggestions')
@limiter.limit('120 per minute')
def company_application_suggestions():

    return application_suggestion_response(
        company_admin(),
        company_scope=True
    )


# =========================================================
# SESSION REVOCATION
# =========================================================

def revoke_customer_applications(
    target,
    action,
    object_id,
    reason
):

    query = ApplicationSession.query.filter(
        ApplicationSession.customer_id == target.id,
        ApplicationSession.revoked.is_(False)
    )

    if action == 'session':

        application = (
            ApplicationSession.query
            .filter_by(
                id=object_id,
                customer_id=target.id
            )
            .first_or_404()
        )

        query = query.filter(
            ApplicationSession.id == application.id
        )

    elif action == 'device':

        device = (
            ApplicationDevice.query
            .filter_by(
                id=object_id,
                customer_id=target.id
            )
            .first_or_404()
        )

        query = query.filter(
            ApplicationSession.device_id == device.id
        )

    elif action == 'all':

        if object_id != target.id:
            abort(404)

    else:

        abort(400)

    sessions = (
        query
        .order_by(ApplicationSession.id)
        .populate_existing()
        .with_for_update()
        .all()
    )

    for application in sessions:

        application.revoke(reason)

    return len(sessions)


# =========================================================
# CUSTOMER ACTIONS
# =========================================================

@accounts.post('/applications/<action>/<object_id>')
@limiter.limit('30 per minute')
def customer_application_action(action, object_id):

    actor = lock_application_customer()

    count = revoke_customer_applications(
        actor,
        action,
        object_id,
        'Signed out by customer'
    )

    if actor.company_id:

        log_company(
            actor,
            (
                f'Customer application sign-out: '
                f'{action}; target={object_id}; '
                f'sessions revoked={count}'
            )
        )

    db.session.commit()

    flash(
        f'{count} application session(s) signed out.',
        'success'
    )

    return redirect(url_for(
        'accounts.application_devices',
        tab=(
            'devices'
            if action == 'device'
            else 'sessions'
        )
    ))


# =========================================================
# COMPANY ACTIONS
# =========================================================

@accounts.post(
    '/company/applications/<customer_id>/<action>/<object_id>'
)
@limiter.limit('30 per minute')
def company_application_action(
    customer_id,
    action,
    object_id
):

    actor = company_admin()

    if customer_id == actor.id:

        target = actor

    else:

        target = employee_target(
            actor,
            customer_id
        )

    if not can_manage_application_customer(
        actor,
        target
    ):
        abort(403)

    count = revoke_customer_applications(
        target,
        action,
        object_id,
        'Signed out by company administrator'
    )

    log_company(
        actor,
        (
            f'Application session management: '
            f'customer={target.id}; '
            f'action={action}; '
            f'target={object_id}; '
            f'sessions revoked={count}'
        )
    )

    db.session.commit()

    flash(
        f'{count} application session(s) signed out.',
        'success'
    )

    return redirect(url_for(
        'accounts.company_applications',
        tab=(
            'devices'
            if action == 'device'
            else 'sessions'
        )
    ))