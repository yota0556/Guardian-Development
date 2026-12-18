"""Exchange a valid TSP application session for a short-lived billing-only web session.

The app bearer stays on the API channel. A one-use, purpose-bound ticket is
posted from the embedded view; no credentials appear in navigation URLs.
"""
import secrets
from datetime import timedelta

from flask import abort, current_app, redirect, request, session, url_for, make_response
from itsdangerous import URLSafeTimedSerializer, BadData

from accounts import accounts, Customer, CustomerSession, CustomerToken, digest, account_available
from management import db, api, csrf, limiter
from application_access import verify_application_access, ApplicationAccessError
from application_auth import application_error, application_response
from application_licensing import ApplicationSession, ApplicationDevice, now
from application_entitlement import application_entitled
from application_legal import application_legal_status
from legal import LegalAcceptanceError

PURPOSE = 'tsp_billing'
SCOPE_KEY = 'tsp_billing_scope'
TICKET_SECONDS = 60
SESSION_MINUTES = 30
PERSONAL_ENDPOINTS = frozenset({
    'accounts.billing_store', 'accounts.billing_suggestions',
    'accounts.billing_portal', 'accounts.billing_start_checkout',
    'accounts.billing_success', 'accounts.billing_cancel',
})
COMPANY_ENDPOINTS = frozenset({
    'accounts.company_billing_store', 'accounts.company_billing_suggestions',
    'accounts.company_billing_portal', 'accounts.company_billing_start_checkout',
    'accounts.company_billing_success', 'accounts.company_billing_cancel',
    'accounts.company_seat_preview', 'accounts.company_seat_execute',
    'accounts.company_seat_status',
})


def billing_endpoint(user):
    if not user.company_id:
        return 'accounts.billing_store'
    if user.role in ('owner', 'admin'):
        return 'accounts.company_billing_store'
    return None


def scope_allows(user, endpoint):
    if not billing_endpoint(user):
        return False
    return endpoint == 'accounts.logout' or endpoint in (
        COMPANY_ENDPOINTS if user.company_id else PERSONAL_ENDPOINTS)


def serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='guardian-tsp-billing-handoff-v1')


def source_valid(source, user):
    if (not source or not account_available(user) or source.customer_id != user.id
            or source.product != 'tsp' or source.revoked or source.expires <= now()):
        return False
    device = db.session.get(ApplicationDevice, source.device_id)
    return bool(device and device.enabled and device.customer_id == user.id)


def check_scope(user, web_session):
    """Called by the account loader before granting ANY customer access."""
    source_id = session.get(SCOPE_KEY)
    source = db.session.get(ApplicationSession, source_id) if isinstance(source_id, str) else None
    if (not web_session or web_session.expires <= now() or not source_valid(source, user)
            or not billing_endpoint(user)):
        session.pop('customer_session', None)
        session.pop(SCOPE_KEY, None)
        abort(401, description='Billing session expired. Return to TSP and reopen Manage Subscription.')
    if not scope_allows(user, request.endpoint):
        if request.method in ('GET', 'HEAD'):
            return redirect(url_for(billing_endpoint(user)), 303)
        abort(403, description='This TSP session is restricted to subscription and billing management.')
    return None


def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


@api.post('/auth/tsp/billing-ticket')
@csrf.exempt
@limiter.limit('10 per minute')
def tsp_billing_ticket():
    try:
        context = verify_application_access()
        source, user = context['session'], context['customer']
        if source.product != 'tsp' or not billing_endpoint(user):
            db.session.rollback()
            return application_error('billing_forbidden', 'Only a TSP personal account or authorized company manager can manage billing.', 403)
        if application_legal_status(user):
            db.session.rollback()
            return application_error('legal_acceptance_required', 'Review Guardian policies in TSP before opening billing.', 403)
        ticket = serializer().dumps({'sid': source.id, 'uid': user.id, 'nonce': secrets.token_urlsafe(32)})
        # Existing table; other token purposes cannot redeem a billing ticket.
        CustomerToken.query.filter_by(customer_id=user.id, purpose=PURPOSE).filter(CustomerToken.expires <= now()).delete(synchronize_session=False)
        db.session.add(CustomerToken(id=digest(ticket), customer_id=user.id, purpose=PURPOSE,
                                     expires=now() + timedelta(seconds=TICKET_SECONDS)))
        db.session.commit()
        return no_store(application_response({'success': True, 'ticket': ticket, 'expires_in': TICKET_SECONDS}))
    except ApplicationAccessError as exc:
        db.session.rollback()
        return application_error(exc.code, exc.message, exc.status)
    except LegalAcceptanceError:
        db.session.rollback()
        return application_error('service_unavailable', 'Guardian legal policies are temporarily unavailable.', 503)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('TSP billing ticket creation failed')
        return application_error('service_unavailable', 'Subscription management is temporarily unavailable.', 503)


@accounts.post('/tsp/billing/exchange')
@csrf.exempt
@limiter.limit('15 per minute')
def tsp_billing_exchange():
    # A custom header cannot be sent by a cross-origin HTML form. Do not add
    # CORS to this endpoint. Only the native embedded view makes this POST.
    if request.headers.get('X-Guardian-Billing-Handoff') != '1':
        abort(403)
    ticket = request.form.get('ticket', '')
    if not ticket or len(ticket) > 2048:
        abort(400)
    try:
        data = serializer().loads(ticket, max_age=TICKET_SECONDS)
        if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in ('uid', 'sid', 'nonce')):
            raise BadData('Invalid ticket')
    except BadData:
        abort(401, description='Billing link expired. Return to TSP and try again.')
    # Lock in the same order as application access and account-security updates.
    user = Customer.query.filter_by(id=data['uid']).populate_existing().with_for_update().first()
    source = ApplicationSession.query.filter_by(id=data['sid']).populate_existing().with_for_update().first()
    record = CustomerToken.query.filter_by(id=digest(ticket), purpose=PURPOSE, customer_id=data['uid']).populate_existing().with_for_update().first()
    if (not record or record.expires <= now() or not source_valid(source, user)
            or not billing_endpoint(user) or not application_entitled(user, 'tsp')):
        db.session.rollback()
        abort(401, description='Billing link is no longer valid. Return to TSP and try again.')
    # Do not replace a normal web sign-in or another account's session.
    old_raw = session.get('customer_session')
    if old_raw:
        old = db.session.get(CustomerSession, digest(old_raw))
        if not session.get(SCOPE_KEY) or (old and old.customer_id != user.id):
            db.session.rollback()
            abort(403, description='Open billing from a new TSP account window.')
        if old:
            db.session.delete(old)
    # Consume exactly once in the same transaction as creating the scoped session.
    if CustomerToken.query.filter_by(id=record.id, purpose=PURPOSE).delete(synchronize_session=False) != 1:
        db.session.rollback()
        abort(401)
    raw = secrets.token_urlsafe(32)
    db.session.add(CustomerSession(id=digest(raw), customer_id=user.id,
        expires=min(source.expires, now() + timedelta(minutes=SESSION_MINUTES))))
    db.session.commit()
    session.clear()
    session['customer_session'] = raw
    session[SCOPE_KEY] = source.id
    return no_store(make_response(redirect(url_for(billing_endpoint(user), q='TSP', plan_q='TSP'), 303)))
