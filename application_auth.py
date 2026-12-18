import re
import secrets

from flask import (
    request,
    jsonify,
    render_template,
    g,
    url_for,
    current_app,
    session,
    redirect
)

from management import (
    db,
    api,
    csrf,
    limiter,
    Product
)

from accounts import (
    accounts,
    Customer,
    CustomerSession,
    digest
)

from sqlalchemy.exc import IntegrityError

from legal import LegalAcceptanceError

from application_legal import (
    application_legal_context,
    accept_application_legal,
    application_legal_status,
)

from customer_admin import account_available
from application_entitlement import application_entitled, entitlement_message
from application_session_policy import session_limit, partition_sessions

from application_licensing import (
    ApplicationDevice,
    ApplicationSession,
    ApplicationAuthorization,
    generate_application_token,
    hash_application_token,
    authorization_expiration,
    application_session_expiration,
    HEARTBEAT_INTERVAL,
    LICENSE_VERIFICATION_INTERVAL,
    AUTHORIZATION_EXPIRATION_SECONDS,
    MAX_CONNECTION_FAILURES,
    now
)


# =========================================================
# CONFIGURATION
# =========================================================

AUTHORIZATION_POLL_INTERVAL = 5

USER_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'

ACTIVE_AUTHORIZATION_STATUSES = (
    'pending',
    'approved'
)


# =========================================================
# RESPONSE HELPERS
# =========================================================

def application_response(data, status=200):

    response = jsonify(data)

    response.status_code = status

    response.headers['Cache-Control'] = 'no-store'

    return response


def application_error(code, message, status=400):

    return application_response({

        'success': False,

        'error': code,

        'message': message

    }, status)


# =========================================================
# AUTHORIZATION CODE HELPERS
# =========================================================

def generate_user_code():

    return ''.join(

        secrets.choice(USER_CODE_ALPHABET)

        for _ in range(8)

    )


def normalize_user_code(value):

    if not isinstance(value, str):

        return ''

    return value.strip().upper().replace('-', '')


def display_user_code(value):

    return f'{value[:4]}-{value[4:]}'


def valid_user_code(value):

    return (

        len(value) == 8

        and all(

            char in USER_CODE_ALPHABET

            for char in value

        )

    )


def valid_text(value, maximum):

    return (

        isinstance(value, str)

        and bool(value.strip())

        and len(value.strip()) <= maximum

        and not any(

            ord(char) < 32

            for char in value

        )

    )


def valid_device_fingerprint(value):

    return (

        isinstance(value, str)

        and re.fullmatch(

            r'[a-f0-9]{64}',

            value

        ) is not None

    )


def request_payload():

    data = request.get_json(silent=True)

    return data if isinstance(data, dict) else {}


# =========================================================
# PRODUCT INFORMATION
# =========================================================

def application_product_name(product_slug):

    product = db.session.get(

        Product,

        product_slug

    )

    if not product:

        return product_slug

    data = product.data or {}

    return (

        data.get('name')

        or data.get('title')

        or product.slug

    )


def application_session_capacity(user, authorization, lock=False):
    product = db.session.get(Product, authorization.product)
    limit = session_limit(product.data if product else None)
    query = ApplicationSession.query.filter_by(
        customer_id=user.id, product=authorization.product, revoked=False
    ).populate_existing()
    if lock:
        query = query.with_for_update()
    expired, same, other = partition_sessions(
        query.all(), authorization.device_fingerprint,
        lambda device_id: db.session.get(ApplicationDevice, device_id)
    )
    return limit, expired, same, other


# =========================================================
# START APPLICATION AUTHORIZATION
# =========================================================

@api.post('/auth/device/start')
@csrf.exempt
@limiter.limit('10 per minute; 60 per hour')
def application_device_start():

    data = request_payload()

    product_slug = data.get('product')

    fingerprint = data.get('device_fingerprint')

    device_name = data.get('device_name')

    platform = data.get('platform')

    application_version = data.get('application_version')


    # -----------------------------------------------------
    # Validate application information
    # -----------------------------------------------------

    if not valid_text(product_slug, 80):

        return application_error(

            'invalid_product',

            'A valid product is required.'

        )

    if not valid_device_fingerprint(fingerprint):

        return application_error(

            'invalid_device',

            'Invalid device identifier.'

        )

    if not valid_text(device_name, 150):

        return application_error(

            'invalid_device_name',

            'A valid device name is required.'

        )

    if not valid_text(platform, 50):

        return application_error(

            'invalid_platform',

            'A valid operating system is required.'

        )

    if not valid_text(application_version, 50):

        return application_error(

            'invalid_version',

            'A valid application version is required.'

        )


    # -----------------------------------------------------
    # Verify product exists
    # -----------------------------------------------------

    product_slug = product_slug.strip()

    product = db.session.get(

        Product,

        product_slug

    )

    if not product:

        return application_error(

            'unknown_product',

            'The requested application does not exist.',

            404

        )


    # -----------------------------------------------------
    # Generate authorization
    # -----------------------------------------------------

    raw_device_code = generate_application_token()

    user_code = generate_user_code()

    authorization = ApplicationAuthorization(

        device_code_hash=hash_application_token(
            raw_device_code
        ),

        user_code=user_code,

        product=product_slug,

        device_fingerprint=fingerprint,

        device_name=device_name.strip(),

        platform=platform.strip(),

        application_version=application_version.strip(),

        status='pending',

        expires=authorization_expiration()

    )

    try:

        db.session.add(authorization)

        db.session.commit()

    except Exception:

        db.session.rollback()

        current_app.logger.exception(

            'Unable to create application authorization'

        )

        return application_error(

            'authorization_unavailable',

            'Unable to start application login.',

            503

        )


    # -----------------------------------------------------
    # Return browser authorization information
    # -----------------------------------------------------

    verification_uri = (

        'https://www.guardiandevelopment.net'

        + url_for('accounts.application_authorize')

    )

    verification_uri_complete = (

        'https://www.guardiandevelopment.net'

        + url_for(

            'accounts.application_authorize',

            code=display_user_code(user_code)

        )

    )

    return application_response({

        'success': True,

        'device_code': raw_device_code,

        'user_code': display_user_code(user_code),

        'verification_uri': verification_uri,

        'verification_uri_complete': (
            verification_uri_complete
        ),

        'expires_in': AUTHORIZATION_EXPIRATION_SECONDS,

        'interval': AUTHORIZATION_POLL_INTERVAL

    })


# =========================================================
# BROWSER AUTHORIZATION
# =========================================================
def lock_browser_application_customer():

    current_customer = g.customer

    if not current_customer:

        return None

    user = (
        Customer.query
        .filter_by(id=current_customer.id)
        .populate_existing()
        .with_for_update()
        .first()
    )

    if not user or not account_available(user):

        return None

    raw = session.get('customer_session')

    if not raw:

        return None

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

        return None

    g.customer = user

    return user

@accounts.route(
    '/application/authorize',
    methods=['GET', 'POST']
)
@limiter.limit('20 per minute')
@limiter.limit('10 per minute', methods=['POST'])
def application_authorize():

    if request.method == 'POST':

        user = lock_browser_application_customer()

    else:

        user = g.customer

    if request.method == 'POST':

        raw_code = request.form.get('code', '')

    else:

        raw_code = request.args.get('code', '')

    code = normalize_user_code(raw_code)
    browser = (request.form if request.method == "POST" else request.args).get("browser") == "1"

    authorization = None

    error = None

    completed = False

    denied = False

    device_conflict = False

    existing_device_name = None
    active_session_limit = 1
    active_session_count = 0


    # -----------------------------------------------------
    # Require an authenticated customer
    # -----------------------------------------------------

    if not user:
        if browser and valid_user_code(code):
            from logistics_signup import PRODUCTS, LOGIN, safe_response
            pending = ApplicationAuthorization.query.filter_by(user_code=code, status="pending").first()
            if pending and not pending.expired and pending.product in PRODUCTS:
                import time
                session.pop("enroute_sso_ticket", None)
                session.pop("logistics_purchase_login", None)
                session[LOGIN] = {"code": code, "product": pending.product, "at": int(time.time())}
                return safe_response(redirect(url_for("accounts.signin"), 303))
        return render_template(

            'application_authorize.html',

            requires_login=True,

            code=display_user_code(code)
                if valid_user_code(code)
                else '',

            authorization=None,

            error=None

        )


    # -----------------------------------------------------
    # Find requested authorization
    # -----------------------------------------------------

    if code:

        if not valid_user_code(code):

            error = 'Invalid authorization code.'

        else:

            query = ApplicationAuthorization.query.filter_by(

                user_code=code

            )

            if request.method == 'POST':

                query = query.with_for_update()

            authorization = query.first()

            if not authorization:

                error = 'Authorization code not found.'

            elif authorization.expired:
                if browser and authorization.product in ('enroute', 'entrak', 'tsp'):
                    from logistics_signup import app_url, safe_response
                    return safe_response(redirect(app_url(authorization.product, "restart"), 303))

                error = 'This authorization code has expired.'

                authorization = None

            elif authorization.status != 'pending':

                error = (

                    'This authorization code has already '

                    'been used or is no longer available.'

                )

                authorization = None


    # -----------------------------------------------------
    # Check customer entitlement
    # -----------------------------------------------------

    if authorization:

        if not application_entitled(user, authorization.product):
            if authorization.product in ('enroute', 'entrak', 'tsp') and account_available(user):
                from logistics_signup import begin_signup
                return begin_signup(authorization.product, user, browser=browser, code=display_user_code(code))

            error = entitlement_message(user, authorization.product) if authorization.product in ('enroute', 'entrak', 'tsp') else (
                'Your Guardian account does not have an active license for this application.'
            )

            authorization = None


    # -----------------------------------------------------
    # Check available application session capacity
    # -----------------------------------------------------

    if authorization:
        active_session_limit, expired, same, other = application_session_capacity(user, authorization)
        active_session_count = len(same) + len(other)
        device_conflict = len(other) >= active_session_limit
        if device_conflict and other:
            existing_device = db.session.get(ApplicationDevice, other[0].device_id)
            existing_device_name = existing_device.name if existing_device else None


    # -----------------------------------------------------
    # Process browser approval
    # -----------------------------------------------------

    if request.method == 'POST' and authorization:

        action = request.form.get('action')

        if action == 'deny':

            authorization.status = 'denied'

            authorization.customer_id = user.id

            db.session.commit()

            denied = True
            if browser and authorization.product in ('enroute', 'entrak'):
                from logistics_signup import app_url, safe_response
                return safe_response(redirect(app_url(authorization.product, "denied"), 303))

            authorization = None

        elif action == 'approve':

            if device_conflict:

                error = (

                    'The application session limit has been reached. '
                    'Sign out of another device before continuing.'

                )

            else:

                try:

                    accept_application_legal(user)

                    authorization.customer_id = user.id

                    authorization.status = 'approved'

                    authorization.approved_at = now()

                    db.session.commit()

                    completed = True
                    if browser and authorization.product in ('enroute', 'entrak'):
                        from logistics_signup import app_url, safe_response
                        return safe_response(redirect(app_url(authorization.product), 303))
                    authorization = None

                except LegalAcceptanceError as exc:

                    db.session.rollback()

                    error = str(exc)

                except IntegrityError:

                    db.session.rollback()

                    error = (

                        'Your acceptance status has changed. '

                        'Please review the current policies '

                        'and try again.'

                    )

        else:

            error = 'Invalid authorization action.'


    # -----------------------------------------------------
    # Render browser authorization page
    # -----------------------------------------------------

    product_name = (

        application_product_name(authorization.product)

        if authorization

        else None

    )

    return render_template(

        'application_authorize.html',

        requires_login=False,
        browser=browser,

        code=display_user_code(code)
            if valid_user_code(code)
            else '',

        authorization=authorization,

        product_name=product_name,

        completed=completed,

        denied=denied,

        error=error,

        device_conflict=device_conflict,

        existing_device_name=existing_device_name,
        active_session_limit=active_session_limit,
        active_session_count=active_session_count,

        legal=(
            application_legal_context(user)
            if authorization
            else None
        )

    )


# =========================================================
# REGISTER OR UPDATE APPLICATION DEVICE
# =========================================================

def register_application_device(user, authorization):

    device = (

        ApplicationDevice.query.filter_by(

            customer_id=user.id,

            fingerprint=authorization.device_fingerprint

        ).with_for_update().first()

    )

    if device:

        if not device.enabled:

            return None

        device.name = authorization.device_name

        device.platform = authorization.platform

        device.last_seen = now()

    else:

        device = ApplicationDevice(

            customer_id=user.id,

            fingerprint=authorization.device_fingerprint,

            name=authorization.device_name,

            platform=authorization.platform,

            enabled=True,

            last_seen=now()

        )

        db.session.add(device)

        db.session.flush()

    return device


# =========================================================
# APPLICATION AUTHORIZATION POLLING
# =========================================================
def lock_poll_authorization(raw_device_code):

    token_hash = hash_application_token(
        raw_device_code
    )

    initial = (
        ApplicationAuthorization.query
        .filter_by(device_code_hash=token_hash)
        .first()
    )

    if not initial:

        return None

    expected_customer_id = initial.customer_id


    # Lock the customer before locking the authorization
    # whenever the authorization belongs to a customer.

    if expected_customer_id:

        (
            Customer.query
            .filter_by(id=expected_customer_id)
            .populate_existing()
            .with_for_update()
            .first()
        )

    authorization = (
        ApplicationAuthorization.query
        .filter_by(device_code_hash=token_hash)
        .populate_existing()
        .with_for_update()
        .first()
    )

    if not authorization:

        return None


    # Browser approval may have occurred between the
    # initial lookup and acquisition of the row lock.
    #
    # Release the authorization lock before acquiring
    # the newly associated customer lock.

    if authorization.customer_id != expected_customer_id:

        expected_customer_id = authorization.customer_id

        db.session.rollback()

        if expected_customer_id:

            (
                Customer.query
                .filter_by(id=expected_customer_id)
                .populate_existing()
                .with_for_update()
                .first()
            )

        authorization = (
            ApplicationAuthorization.query
            .filter_by(device_code_hash=token_hash)
            .populate_existing()
            .with_for_update()
            .first()
        )

        if not authorization:

            return None

        if authorization.customer_id != expected_customer_id:

            db.session.rollback()

            return None

    return authorization

@api.post('/auth/device/poll')
@csrf.exempt
@limiter.limit('30 per minute; 600 per hour')
def application_device_poll():

    data = request_payload()

    raw_device_code = data.get('device_code')

    if not valid_text(raw_device_code, 150):

        return application_error(

            'invalid_device_code',

            'Invalid device authorization code.'

        )


    # -----------------------------------------------------
    # Lock authorization
    # -----------------------------------------------------

    authorization = lock_poll_authorization(
        raw_device_code
    )

    if not authorization:

        return application_error(

            'invalid_device_code',

            'Authorization not found.',

            404

        )


    # -----------------------------------------------------
    # Expiration and terminal states
    # -----------------------------------------------------

    if authorization.status == 'consumed':

        return application_error(

            'authorization_consumed',

            'This authorization has already been used.',

            409

        )

    if authorization.status == 'denied':

        return application_error(

            'access_denied',

            'Application authorization was denied.',

            403

        )

    if authorization.expired:

        authorization.status = 'expired'

        db.session.commit()

        return application_error(

            'expired_token',

            'Application authorization has expired.',

            410

        )


    # -----------------------------------------------------
    # Enforce polling interval
    # -----------------------------------------------------

    timestamp = now()

    if authorization.last_polled:

        elapsed = (

            timestamp - authorization.last_polled

        ).total_seconds()

        if elapsed < AUTHORIZATION_POLL_INTERVAL:

            return application_error(

                'slow_down',

                'Please wait before polling again.',

                429

            )

    authorization.last_polled = timestamp


    # -----------------------------------------------------
    # Await browser approval
    # -----------------------------------------------------

    if authorization.status == 'pending':

        db.session.commit()

        return application_response({

            'success': False,

            'error': 'authorization_pending',

            'message': 'Waiting for browser authorization.',

            'interval': AUTHORIZATION_POLL_INTERVAL

        }, 202)

    if authorization.status != 'approved':

        db.session.rollback()

        return application_error(

            'invalid_authorization',

            'Authorization is no longer available.',

            403

        )


    # -----------------------------------------------------
    # Lock customer and recheck entitlement
    # -----------------------------------------------------

    user = (

        Customer.query.filter_by(

            id=authorization.customer_id

        ).populate_existing().with_for_update().first()

    )

    if (

        not account_available(user)

        or not application_entitled(user, authorization.product)

    ):

        authorization.status = 'denied'

        db.session.commit()

        return application_error(

            'license_required',

            entitlement_message(user, authorization.product),

            403

        )

    # -----------------------------------------------------
    # Verify legal acceptance before issuing a session
    # -----------------------------------------------------

    try:

        legal_status = application_legal_status(user)

    except LegalAcceptanceError:

        db.session.rollback()

        return application_error(

            'service_unavailable',

            'Guardian legal policies are temporarily '
            'unavailable.',

            503

        )

    if legal_status:

        authorization.status = 'denied'

        db.session.commit()

        return application_error(

            legal_status['error'],

            legal_status['message'],

            403

        )

    # -----------------------------------------------------
    # Enforce the configured product limit under the customer lock.
    # -----------------------------------------------------
    limit, expired, same, other = application_session_capacity(user, authorization, lock=True)
    if len(other) >= limit:
        authorization.status = 'denied'
        db.session.commit()
        return application_error(
            'device_limit_reached',
            f'This application allows {limit} active device session(s). Sign out of another device.',
            409
        )
    # Never revoke another active device merely because this login succeeds.
    for old_session in expired:
        old_session.revoke('Session expired')
    for old_session in same:
        old_session.revoke('Replaced by new login on the same device')
    db.session.flush()


    # -----------------------------------------------------
    # Register device
    # -----------------------------------------------------

    device = register_application_device(

        user,

        authorization

    )

    if not device:

        authorization.status = 'denied'

        db.session.commit()

        return application_error(

            'device_disabled',

            'This device is not authorized.',

            403

        )


    # -----------------------------------------------------
    # Create application session
    # -----------------------------------------------------

    raw_token = generate_application_token()

    application_session = ApplicationSession(

        customer_id=user.id,

        device_id=device.id,

        product=authorization.product,

        token_hash=hash_application_token(raw_token),

        application_version=authorization.application_version,

        expires=application_session_expiration(),

        last_heartbeat=timestamp,

        last_verified=timestamp,

        revoked=False

    )

    authorization.status = 'consumed'

    authorization.consumed_at = timestamp

    try:

        db.session.add(application_session)

        db.session.commit()

    except Exception:

        db.session.rollback()

        current_app.logger.exception(

            'Unable to create application session'

        )

        return application_error(

            'session_unavailable',

            'Unable to create application session.',

            503

        )


    # -----------------------------------------------------
    # Return persistent application credentials
    # -----------------------------------------------------

    return application_response({

        'success': True,

        'access_token': raw_token,

        'token_type': 'Bearer',

        'session_id': application_session.id,

        'device_id': device.id,

        'product': application_session.product,

        'expires_at': (

            application_session.expires.isoformat() + 'Z'

        ),

        'customer': {

            'id': user.id,

            'username': user.username,

            'name': user.name,

            'account_type': (

                'company' if user.company_id else 'personal'

            )

        },

        'license': {

            'authorized': True,

            'heartbeat_interval': HEARTBEAT_INTERVAL,

            'verification_interval': (

                LICENSE_VERIFICATION_INTERVAL

            ),

            'max_connection_failures': (

                MAX_CONNECTION_FAILURES

            )

        }

    })


# =========================================================
# APPLICATION BEARER TOKEN
# =========================================================

def get_application_bearer_token():

    authorization = request.headers.get(

        'Authorization',

        ''

    )

    scheme, separator, token = authorization.partition(' ')

    if (

        not separator

        or scheme.lower() != 'bearer'

        or not valid_text(token, 150)

    ):

        return None

    return token


def get_application_session(lock=False):

    raw_token = get_application_bearer_token()

    if not raw_token:

        return None

    query = ApplicationSession.query.filter_by(

        token_hash=hash_application_token(raw_token)

    )

    if lock:

        query = query.with_for_update()

    return query.first()


# =========================================================
# APPLICATION LOGOUT
# =========================================================

@api.post('/auth/logout')
@csrf.exempt
@limiter.limit('20 per minute')
def application_logout():

    application_session = get_application_session(

        lock=True

    )

    if not application_session:

        return application_error(

            'invalid_session',

            'Application session not found.',

            401

        )

    application_session.revoke(

        'Customer signed out of application'

    )

    db.session.commit()

    return application_response({

        'success': True,

        'message': 'Application session revoked.'

    })