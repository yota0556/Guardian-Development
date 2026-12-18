"""First-party EnRoute web sign-in, using Guardian's normal account session.

The front channel carries encrypted, short-lived, purpose-bound tickets only.
Approval is not recorded until EnRoute returns an assertion with the matching
private device code over the back channel. No arbitrary redirect URLs.
"""
import json
import os
import re
from urllib.parse import urlencode
from cryptography.fernet import Fernet, InvalidToken
from flask import request, session, g, redirect, url_for, make_response, render_template
from management import db, api, csrf, limiter
from accounts import accounts, Customer
from customer_admin import account_available
from application_auth import application_error, application_entitled, application_device_poll
from application_entitlement import entitlement_message
from application_licensing import ApplicationAuthorization, hash_application_token, now
from application_legal import application_legal_context, application_legal_status
from legal import LegalAcceptanceError

ORIGIN='https://enroute.guardiandevelopment.net'
SESSION_KEY='enroute_sso_ticket'

def key():
    value=os.environ.get('ENROUTE_SSO_KEY','')
    if not value:return None
    try:return Fernet(value.encode('ascii'))
    except (ValueError,UnicodeError):return None

def encode(data):return key().encrypt(json.dumps(data,separators=(',',':')).encode()).decode()

def decode(value,kind):
    if not key() or not isinstance(value,str) or len(value)>4096:raise ValueError('Invalid ticket')
    try:data=json.loads(key().decrypt(value.encode('ascii'),ttl=600 if kind=='request' else 120))
    except (InvalidToken,UnicodeError,ValueError,TypeError):raise ValueError('Invalid ticket') from None
    if not isinstance(data,dict) or data.get('kind')!=kind or data.get('product')!='enroute' or data.get('origin')!=ORIGIN:raise ValueError('Invalid ticket')
    if any(not isinstance(data.get(k),str) or not re.fullmatch(r'[0-9a-f]{64}',data[k]) for k in ('state','deviceHash')):raise ValueError('Invalid ticket')
    if data.get('mode') not in ('driver','desktop','workspaces','share'):raise ValueError('Invalid ticket')
    return data

def return_to_enroute(mode,**params):
    query={'driver':'?driver=1','desktop':'','workspaces':'?driver=1&workspaces=1','share':'?share=1'}.get(mode,'?driver=1')
    response=make_response(redirect(ORIGIN+'/account.html'+query+'#'+urlencode(params),303))
    response.headers['Cache-Control']='no-store';response.headers['Referrer-Policy']='no-referrer'
    return response

def continue_after_login():
    """Called only after Guardian password/MFA verification succeeds."""
    ticket=session.get(SESSION_KEY)
    if not ticket:return None
    try:decode(ticket,'request')
    except ValueError:
        session.pop(SESSION_KEY,None)
        from logistics_signup import app_url, safe_response
        return safe_response(redirect(app_url('enroute', 'restart'),303))
    return redirect(url_for('accounts.enroute_sign_in'),303)

@accounts.get('/enroute-sign-in')
@limiter.limit('20 per minute')
def enroute_sign_in():
    supplied=request.args.get('ticket')
    ticket=supplied if supplied is not None else session.get(SESSION_KEY)
    try:claims=decode(ticket,'request')
    except ValueError:
        session.pop(SESSION_KEY,None);return return_to_enroute('driver',guardian_error='expired')
    # A GET can start login, but can never approve a device or issue an access token.
    auth=ApplicationAuthorization.query.filter_by(device_code_hash=claims['deviceHash'],product='enroute').first()
    if not auth or auth.expired or auth.status!='pending':
        session.pop(SESSION_KEY,None);return return_to_enroute(claims['mode'],guardian_error='expired')
    if not g.customer:
        session.pop("logistics_browser_login", None)
        session.pop("logistics_purchase_login", None)
        session[SESSION_KEY]=ticket
        response=make_response(redirect(url_for('accounts.signin'),303));response.headers['Referrer-Policy']='no-referrer';return response
    session.pop(SESSION_KEY,None)
    user=g.customer
    if not account_available(user) or not application_entitled(user,'enroute'):
        if account_available(user):
            from logistics_signup import begin_signup
            return begin_signup('enroute', user, browser=True)
        # Show the reason on Guardian itself; older EnRoute clients need no update.
        target = return_to_enroute(claims['mode'],guardian_error='license_required').headers['Location']
        response = make_response(render_template('guardian_logistics_denied.html', message=entitlement_message(user,'enroute'), return_url=target), 403)
        response.headers['Cache-Control']='no-store'
        response.headers['Referrer-Policy']='no-referrer'
        return response
    # Do NOT accept policies silently. Legacy explicit approval remains available.
    try:context=application_legal_context(user)
    except LegalAcceptanceError:return return_to_enroute(claims['mode'],guardian_error='legal_required')
    if context['required'] or context['blocked']:return return_to_enroute(claims['mode'],guardian_error='legal_required')
    assertion=encode({**claims,'kind':'assertion','subject':str(user.id)})
    return return_to_enroute(claims['mode'],guardian_sso=assertion)

@api.post('/auth/enroute/complete')
@csrf.exempt
@limiter.limit('20 per minute; 300 per hour')
def enroute_complete():
    data=request.get_json(silent=True)
    if not isinstance(data,dict):return application_error('invalid_request','Invalid request.',400)
    code=data.get('device_code')
    if not isinstance(code,str) or not 40<=len(code)<=150:return application_error('invalid_request','Invalid device code.',400)
    try:claims=decode(data.get('assertion'),'assertion')
    except ValueError:return application_error('invalid_assertion','Sign-in expired.',401)
    if claims['deviceHash']!=hash_application_token(code) or not isinstance(claims.get('subject'),str) or not claims['subject']:
        return application_error('invalid_assertion','Sign-in does not match the request.',401)
    # Customer first, authorization second, matching the existing device lock order.
    user=Customer.query.filter_by(id=claims['subject']).populate_existing().with_for_update().first()
    if not account_available(user) or not application_entitled(user,'enroute'):
        message=entitlement_message(user,'enroute');db.session.rollback();return application_error('license_required',message,403)
    try:legal_status=application_legal_status(user)
    except LegalAcceptanceError:
        db.session.rollback();return application_error('service_unavailable','Legal policy service unavailable.',503)
    if legal_status:
        db.session.rollback();return application_error('legal_acceptance_required','Current policies require explicit acceptance.',403)
    auth=ApplicationAuthorization.query.filter_by(device_code_hash=claims['deviceHash'],product='enroute').populate_existing().with_for_update().first()
    if not auth or auth.expired or auth.status not in ('pending','approved') or (auth.status=='approved' and auth.customer_id!=user.id):
        db.session.rollback();return application_error('invalid_authorization','Sign-in expired or already used.',409)
    if auth.status=='pending':
        auth.customer_id=user.id;auth.status='approved';auth.approved_at=now()
    db.session.commit()
    # Existing issuance logic rechecks entitlement, legal acceptance, device limits,
    # disabled devices and consumes the code exactly once. No alternate token path.
    return application_device_poll()
