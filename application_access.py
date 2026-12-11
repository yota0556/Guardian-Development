"""
Guardian Development
Application License Verification and Heartbeats
"""

import os

from flask import request
from application_legal import application_legal_status
from legal import LegalAcceptanceError

from management import (
    db,
    api,
    csrf,
    limiter
)

from accounts import Customer, Company

from customer_admin import account_available

from application_entitlement import entitlement_message
from application_entitlement import (
    application_entitled,
    application_requires_license,
)

from application_auth import (
    application_response,
    application_error,
    get_application_bearer_token,
    request_payload,
    valid_device_fingerprint,
    valid_text
)

from application_licensing import (
    ApplicationSession,
    ApplicationDevice,
    hash_application_token,
    HEARTBEAT_INTERVAL,
    LICENSE_VERIFICATION_INTERVAL,
    DEVELOPMENT_VERIFICATION_INTERVAL,
    MAX_CONNECTION_FAILURES,
    now
)


# =========================================================
# CONFIGURATION
# =========================================================

def development_verification_enabled():

    return os.getenv(

        'GUARDIAN_APPLICATION_DEVELOPMENT_MODE',

        'false'

    ).strip().lower() in (

        'true',

        '1',

        'yes'

    )


def verification_interval():

    if development_verification_enabled():

        return DEVELOPMENT_VERIFICATION_INTERVAL

    return LICENSE_VERIFICATION_INTERVAL


def heartbeat_interval():

    if development_verification_enabled():

        return DEVELOPMENT_VERIFICATION_INTERVAL

    return HEARTBEAT_INTERVAL


# =========================================================
# APPLICATION ACCESS ERRORS
# =========================================================

class ApplicationAccessError(Exception):

    def __init__(self, code, message, status=403):

        super().__init__(message)

        self.code = code

        self.message = message

        self.status = status


# =========================================================
# VERIFY APPLICATION SESSION
# =========================================================

def verify_application_access():

    raw_token = get_application_bearer_token()

    if not raw_token:

        raise ApplicationAccessError(

            'authentication_required',

            'Application authentication is required.',

            401

        )


    # -----------------------------------------------------
    # Locate application session
    # -----------------------------------------------------

    token_hash = hash_application_token(raw_token)

    existing = ApplicationSession.query.filter_by(

        token_hash=token_hash

    ).first()

    if not existing:

        raise ApplicationAccessError(

            'invalid_session',

            'Application session not found.',

            401

        )

    customer_id = existing.customer_id

    session_id = existing.id


    # -----------------------------------------------------
    # Lock customer before session
    # -----------------------------------------------------

    user = Customer.query.filter_by(

        id=customer_id

    ).populate_existing().with_for_update().first()

    application_session = (

        ApplicationSession.query.filter_by(

            id=session_id,

            token_hash=token_hash

        ).populate_existing().with_for_update().first()

    )

    if not application_session:

        raise ApplicationAccessError(

            'invalid_session',

            'Application session not found.',

            401

        )


    # -----------------------------------------------------
    # Verify session status
    # -----------------------------------------------------

    if application_session.revoked:

        raise ApplicationAccessError(

            'session_revoked',

            'Your application session has been revoked.',

            401

        )

    if application_session.expires <= now():

        application_session.revoke(

            'Application session expired'

        )

        db.session.commit()

        raise ApplicationAccessError(

            'session_expired',

            'Your application session has expired.',

            401

        )


    # -----------------------------------------------------
    # Verify customer account
    # -----------------------------------------------------

    if not account_available(user):

        application_session.revoke(

            'Customer account unavailable'

        )

        db.session.commit()

        raise ApplicationAccessError(

            'account_unavailable',

            'Your Guardian account is unavailable.',

            403

        )


    # -----------------------------------------------------
    # Verify registered device
    # -----------------------------------------------------

    device = ApplicationDevice.query.filter_by(

        id=application_session.device_id,

        customer_id=user.id

    ).populate_existing().with_for_update().first()

    if not device or not device.enabled:

        application_session.revoke(

            'Registered device unavailable'

        )

        db.session.commit()

        raise ApplicationAccessError(

            'device_disabled',

            'This device is no longer authorized.',

            403

        )


    # -----------------------------------------------------
    # Verify application product
    # -----------------------------------------------------

    product = request.headers.get(

        'X-Guardian-Product',

        ''

    )

    if product != application_session.product:

        raise ApplicationAccessError(

            'product_mismatch',

            'This session belongs to another application.',

            403

        )


    # -----------------------------------------------------
    # Verify device identifier
    # -----------------------------------------------------

    fingerprint = request.headers.get(

        'X-Guardian-Device',

        ''

    )

    if (

        not valid_device_fingerprint(fingerprint)

        or fingerprint != device.fingerprint

    ):

        raise ApplicationAccessError(

            'device_mismatch',

            'The registered device does not match.',

            403

        )


    # -----------------------------------------------------
    # Verify current software entitlement
    # -----------------------------------------------------

    if not application_entitled(
        user,
        application_session.product
    ):

        raise ApplicationAccessError(

            'license_required',

            entitlement_message(user, application_session.product),

            403

        )


    return {

        'session': application_session,

        'customer': user,

        'device': device

    }


# =========================================================
# BUILD APPLICATION ACCESS RESPONSE
# =========================================================

def build_access_response(context):

    application_session = context['session']

    user = context['customer']

    device = context['device']

    timestamp = now()
    company = db.session.get(Company, user.company_id) if user.company_id else None

    return {

        'success': True,

        'authorized': True,

        'server_time': timestamp.isoformat() + 'Z',

        'product': application_session.product,

        'session': {

            'id': application_session.id,

            'expires_at': (

                application_session.expires.isoformat() + 'Z'

            ),

            'last_heartbeat': (

                application_session.last_heartbeat.isoformat() + 'Z'

                if application_session.last_heartbeat

                else None

            ),

            'last_verified': (

                application_session.last_verified.isoformat() + 'Z'

                if application_session.last_verified

                else None

            )

        },

        'customer': {

            'id': user.id,

            'username': user.username,

            'name': user.name,

            'account_type': (

                'company' if user.company_id else 'personal'

            ),

            'company_id': user.company_id,

            'company_name': company.name if company else None,

            'company_role': user.role if company else None

        },

        'device': {

            'id': device.id,

            'name': device.name,

            'platform': device.platform

        },

        'license': {

            'required': application_requires_license(
                application_session.product
            ),

            'authorized': True,

            'product_scope': {'enroute': 'personal', 'entrak': 'company'}.get(application_session.product),
            'seat_assigned': application_session.product == 'entrak',

            'heartbeat_interval': heartbeat_interval(),

            'verification_interval': verification_interval(),

            'max_connection_failures': MAX_CONNECTION_FAILURES,

            'development_mode': (

                development_verification_enabled()

            )

        }

    }


# =========================================================
# PROCESS APPLICATION ACCESS REQUEST
# =========================================================

def process_application_access(full_verification=False):

    try:

        context = verify_application_access()

        # -------------------------------------------------
        # Verify current legal acceptance
        # -------------------------------------------------

        try:

            legal_status = application_legal_status(
                context['customer']
            )

        except LegalAcceptanceError:

            raise ApplicationAccessError(

                'service_unavailable',

                'Guardian legal policies are temporarily '
                'unavailable.',

                503

            )

        if legal_status:

            raise ApplicationAccessError(

                legal_status['error'],

                legal_status['message'],

                403

            )

        application_session = context['session']

        device = context['device']

        timestamp = now()


        # -------------------------------------------------
        # Update activity
        # -------------------------------------------------

        application_session.last_heartbeat = timestamp

        device.last_seen = timestamp


        # -------------------------------------------------
        # Update application version
        # -------------------------------------------------

        if request.method == 'POST':

            data = request_payload()

            version = data.get('application_version')

            if version is not None:

                if not valid_text(version, 50):

                    raise ApplicationAccessError(

                        'invalid_version',

                        'Invalid application version.',

                        400

                    )

                application_session.application_version = (

                    version.strip()

                )


        # -------------------------------------------------
        # Record full verification
        # -------------------------------------------------

        if full_verification:

            application_session.last_verified = timestamp


        # -------------------------------------------------
        # Commit activity
        # -------------------------------------------------

        response = build_access_response(context)

        db.session.commit()

        return application_response(response)


    except ApplicationAccessError as exc:

        db.session.rollback()

        return application_response({

            'success': False,

            'authorized': False,

            'error': exc.code,

            'message': exc.message

        }, exc.status)


    except Exception:

        db.session.rollback()

        from flask import current_app

        current_app.logger.exception(

            'Application access verification failed'

        )

        return application_error(

            'service_unavailable',

            'Guardian license verification is temporarily unavailable.',

            503

        )


# =========================================================
# FULL LICENSE VERIFICATION
# =========================================================

@api.post('/license/verify')
@csrf.exempt
@limiter.limit('30 per minute')
def application_license_verify():

    return process_application_access(

        full_verification=True

    )


# =========================================================
# APPLICATION HEARTBEAT
# =========================================================

@api.post('/license/heartbeat')
@csrf.exempt
@limiter.limit('30 per minute')
def application_license_heartbeat():

    return process_application_access(

        full_verification=False

    )


# =========================================================
# RESTORE APPLICATION SESSION
# =========================================================

@api.get('/license/session')
@limiter.limit('30 per minute')
def application_license_session():

    return process_application_access(

        full_verification=True

    )