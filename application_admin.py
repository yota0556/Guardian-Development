"""
Guardian Development
Application Administration
"""

from flask import (
    abort,
    request,
    render_template,
    redirect,
    url_for,
    flash
)

from flask_login import login_required

from sqlalchemy import or_

from management import db, admin, limiter

from accounts import Customer, Company

from customer_admin import record_customer_action

from application_licensing import (
    ApplicationDevice,
    ApplicationSession,
    now
)


# =========================================================
# CONFIGURATION
# =========================================================

PAGE_SIZES = (10, 25, 50, 100)


# =========================================================
# DASHBOARD STATISTICS
# =========================================================

def application_statistics():

    timestamp = now()

    return {
        'devices': ApplicationDevice.query.count(),

        'active_sessions': ApplicationSession.query.filter(
            ApplicationSession.revoked.is_(False),
            ApplicationSession.expires > timestamp
        ).count(),

        'disabled_devices': ApplicationDevice.query.filter_by(
            enabled=False
        ).count(),

        'revoked_sessions': ApplicationSession.query.filter_by(
            revoked=True
        ).count(),

        'expired_sessions': ApplicationSession.query.filter(
            ApplicationSession.revoked.is_(False),
            ApplicationSession.expires <= timestamp
        ).count()
    }


# =========================================================
# FILTERS
# =========================================================

def application_filters():

    search = request.args.get('q', '').strip()[:150]

    status = request.args.get('status', 'all')

    tab = request.args.get('tab', 'sessions')

    page = max(
        1,
        request.args.get('page', 1, type=int)
    )

    per_page = request.args.get(
        'per_page',
        25,
        type=int
    )

    if per_page not in PAGE_SIZES:
        per_page = 25

    if tab not in ('sessions', 'devices'):
        tab = 'sessions'

    valid_statuses = (
        ('all', 'active', 'revoked', 'expired')
        if tab == 'sessions'
        else ('all', 'enabled', 'disabled')
    )

    if status not in valid_statuses:
        status = 'all'

    return {
        'search': search,
        'status': status,
        'tab': tab,
        'page': page,
        'per_page': per_page
    }


def application_search_pattern(value):

    value = (
        value
        .replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )

    return f'%{value}%'


# =========================================================
# APPLICATION SESSION QUERY
# =========================================================

def application_session_query(filters):

    timestamp = now()

    query = (
        db.session.query(
            ApplicationSession,
            ApplicationDevice,
            Customer,
            Company
        )
        .join(
            ApplicationDevice,
            ApplicationDevice.id == ApplicationSession.device_id
        )
        .join(
            Customer,
            Customer.id == ApplicationSession.customer_id
        )
        .outerjoin(
            Company,
            Company.id == Customer.company_id
        )
    )

    if filters['search']:

        pattern = application_search_pattern(
            filters['search']
        )

        query = query.filter(or_(
            Customer.username.ilike(pattern, escape='\\'),
            Customer.name.ilike(pattern, escape='\\'),
            Customer.email.ilike(pattern, escape='\\'),
            Company.name.ilike(pattern, escape='\\'),
            ApplicationDevice.name.ilike(pattern, escape='\\'),
            ApplicationSession.product.ilike(pattern, escape='\\'),
            ApplicationSession.application_version.ilike(
                pattern,
                escape='\\'
            ),
            ApplicationSession.id == filters['search']
        ))

    status = filters['status']

    if status == 'active':

        query = query.filter(
            ApplicationSession.revoked.is_(False),
            ApplicationSession.expires > timestamp
        )

    elif status == 'revoked':

        query = query.filter(
            ApplicationSession.revoked.is_(True)
        )

    elif status == 'expired':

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
# APPLICATION DEVICE QUERY
# =========================================================

def application_device_query(filters):

    query = (
        db.session.query(
            ApplicationDevice,
            Customer,
            Company
        )
        .join(
            Customer,
            Customer.id == ApplicationDevice.customer_id
        )
        .outerjoin(
            Company,
            Company.id == Customer.company_id
        )
    )

    if filters['search']:

        pattern = application_search_pattern(
            filters['search']
        )

        query = query.filter(or_(
            Customer.username.ilike(pattern, escape='\\'),
            Customer.name.ilike(pattern, escape='\\'),
            Customer.email.ilike(pattern, escape='\\'),
            Company.name.ilike(pattern, escape='\\'),
            ApplicationDevice.name.ilike(pattern, escape='\\'),
            ApplicationDevice.platform.ilike(pattern, escape='\\'),
            ApplicationDevice.id == filters['search']
        ))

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
# APPLICATION ADMINISTRATION DASHBOARD
# =========================================================

@admin.get('/applications')
@login_required
def applications():

    filters = application_filters()

    if filters['tab'] == 'sessions':

        query = application_session_query(filters)

    else:

        query = application_device_query(filters)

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
                    ApplicationSession.device_id.in_(device_ids),
                    ApplicationSession.revoked.is_(False),
                    ApplicationSession.expires > now()
                )
                .group_by(ApplicationSession.device_id)
                .all()
            )

            device_session_counts = dict(counts)

    return render_template(
        'admin_applications.html',
        stats=application_statistics(),
        filters=filters,
        pagination=pagination,
        device_session_counts=device_session_counts,
        page_sizes=PAGE_SIZES,
        timestamp=now()
    )


# =========================================================
# ADMINISTRATIVE ACTION HELPERS
# =========================================================

def application_action_reason():

    reason = request.form.get('reason', '').strip()

    if not reason or len(reason) > 2000:

        raise ValueError(
            'A reason between 1 and 2000 characters is required.'
        )

    return reason


def lock_application_customer(customer_id):

    customer = (
        Customer.query
        .filter_by(id=customer_id)
        .populate_existing()
        .with_for_update()
        .first()
    )

    if not customer:
        abort(404)

    return customer


def revoke_application_sessions(query, reason):

    sessions = (
        query
        .filter(ApplicationSession.revoked.is_(False))
        .order_by(ApplicationSession.id)
        .populate_existing()
        .with_for_update()
        .all()
    )

    for application_session in sessions:

        application_session.revoke(reason)

    return len(sessions)


# =========================================================
# REVOKE INDIVIDUAL APPLICATION SESSION
# =========================================================

@admin.post('/applications/sessions/<session_id>/revoke')
@login_required
@limiter.limit('30 per minute')
def application_revoke_session(session_id):

    try:

        reason = application_action_reason()

    except ValueError as exc:

        flash(str(exc), 'error')

        return redirect(url_for(
            'admin.applications',
            tab='sessions'
        ))

    existing = db.session.get(
        ApplicationSession,
        session_id
    )

    if not existing:
        abort(404)

    customer = lock_application_customer(
        existing.customer_id
    )

    application_session = (
        ApplicationSession.query
        .filter_by(
            id=session_id,
            customer_id=customer.id
        )
        .populate_existing()
        .with_for_update()
        .first()
    )

    if not application_session:
        abort(404)

    if application_session.revoked:

        db.session.rollback()

        flash('This session is already revoked.', 'info')

    else:

        application_session.revoke(reason)

        record_customer_action(
            target_type='customer',
            target_id=customer.id,
            action='application_session_revoked',
            reason=reason,
            details={
                'session_id': application_session.id,
                'device_id': application_session.device_id,
                'product': application_session.product
            }
        )

        db.session.commit()

        flash(
            'Application session successfully revoked.',
            'success'
        )

    return redirect(url_for(
        'admin.applications',
        tab='sessions'
    ))


# =========================================================
# REVOKE ALL CUSTOMER APPLICATION SESSIONS
# =========================================================

@admin.post('/applications/customers/<customer_id>/revoke')
@login_required
@limiter.limit('20 per minute')
def application_revoke_customer_sessions(customer_id):

    try:

        reason = application_action_reason()

    except ValueError as exc:

        flash(str(exc), 'error')

        return redirect(url_for('admin.applications'))

    customer = lock_application_customer(customer_id)

    count = revoke_application_sessions(
        ApplicationSession.query.filter_by(
            customer_id=customer.id
        ),
        reason
    )

    record_customer_action(
        target_type='customer',
        target_id=customer.id,
        action='application_sessions_revoked',
        reason=reason,
        details={
            'sessions_revoked': count
        }
    )

    db.session.commit()

    flash(
        f'{count} application session(s) revoked.',
        'success'
    )

    return redirect(url_for('admin.applications'))


# =========================================================
# DISABLE OR ENABLE APPLICATION DEVICE
# =========================================================

@admin.post('/applications/devices/<device_id>/status')
@login_required
@limiter.limit('30 per minute')
def application_device_status(device_id):

    action = request.form.get('action')

    if action not in ('enable', 'disable'):
        abort(400)

    try:

        reason = application_action_reason()

    except ValueError as exc:

        flash(str(exc), 'error')

        return redirect(url_for(
            'admin.applications',
            tab='devices'
        ))

    existing = db.session.get(
        ApplicationDevice,
        device_id
    )

    if not existing:
        abort(404)

    customer = lock_application_customer(
        existing.customer_id
    )

    device = (
        ApplicationDevice.query
        .filter_by(
            id=device_id,
            customer_id=customer.id
        )
        .populate_existing()
        .with_for_update()
        .first()
    )

    if not device:
        abort(404)

    previous_status = device.enabled

    device.enabled = action == 'enable'

    count = 0

    if action == 'disable':

        count = revoke_application_sessions(
            ApplicationSession.query.filter_by(
                customer_id=customer.id,
                device_id=device.id
            ),
            reason
        )

    record_customer_action(
        target_type='customer',
        target_id=customer.id,
        action=(
            'application_device_enabled'
            if device.enabled
            else 'application_device_disabled'
        ),
        reason=reason,
        details={
            'device_id': device.id,
            'device_name': device.name,
            'previous_enabled': previous_status,
            'enabled': device.enabled,
            'sessions_revoked': count
        }
    )

    db.session.commit()

    if device.enabled:

        flash(
            'Device enabled. The customer may authorize it again.',
            'success'
        )

    else:

        flash(
            f'Device disabled. {count} session(s) revoked.',
            'success'
        )

    return redirect(url_for(
        'admin.applications',
        tab='devices'
    ))

# =========================================================
# APPLICATION SEARCH AUTOCOMPLETE
# =========================================================

@admin.get('/applications/suggestions')
@login_required
@limiter.limit('120 per minute')
def application_suggestions():

    from flask import jsonify

    filters = application_filters()

    search = filters['search']

    if len(search) < 2:

        return jsonify({
            'suggestions': []
        })

    suggestions = []

    seen = set()

    def add_suggestion(value, category, description=''):

        if not value:
            return

        if search.casefold() not in value.casefold():
            return

        key = (value.casefold(), category)

        if key in seen:
            return

        seen.add(key)

        suggestions.append({
            'value': value,
            'category': category,
            'description': description
        })

    if filters['tab'] == 'sessions':

        rows = application_session_query(
            filters
        ).limit(50).all()

        for session, device, customer, company in rows:

            add_suggestion(
                customer.name,
                'Customer',
                customer.username
            )

            add_suggestion(
                customer.username,
                'Username',
                customer.name
            )

            if company:

                add_suggestion(
                    company.name,
                    'Company'
                )

            add_suggestion(
                device.name,
                'Device',
                device.platform
            )

            add_suggestion(
                session.product,
                'Application'
            )

            add_suggestion(
                session.application_version,
                'Version',
                session.product
            )

    else:

        rows = application_device_query(
            filters
        ).limit(50).all()

        for device, customer, company in rows:

            add_suggestion(
                customer.name,
                'Customer',
                customer.username
            )

            add_suggestion(
                customer.username,
                'Username',
                customer.name
            )

            if company:

                add_suggestion(
                    company.name,
                    'Company'
                )

            add_suggestion(
                device.name,
                'Device',
                device.platform
            )

            add_suggestion(
                device.platform,
                'Operating system'
            )

    suggestions.sort(
        key=lambda item: (
            not item['value'].casefold().startswith(
                search.casefold()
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