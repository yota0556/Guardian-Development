"""
Guardian Development
Central Application Licensing System
"""

import secrets
import hashlib

from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from management import db


# =========================================================
# APPLICATION LICENSING CONFIGURATION
# =========================================================

HEARTBEAT_INTERVAL = 60

LICENSE_VERIFICATION_INTERVAL = 3600

DEVELOPMENT_VERIFICATION_INTERVAL = 15

MAX_CONNECTION_FAILURES = 3

AUTHORIZATION_EXPIRATION_SECONDS = 600

APPLICATION_SESSION_DAYS = 30

DEFAULT_DEVICE_LIMIT = 1


AUTHORIZATION_STATUSES = (

    'pending',

    'approved',

    'denied',

    'expired',

    'consumed'

)


# =========================================================
# HELPERS
# =========================================================

def now():

    return datetime.now(
        timezone.utc
    ).replace(tzinfo=None)


def generate_id():

    return secrets.token_hex(16)


def generate_application_token():

    return secrets.token_urlsafe(48)


def hash_application_token(token):

    return hashlib.sha256(
        token.encode('utf-8')
    ).hexdigest()


def application_session_expiration():

    return now() + timedelta(
        days=APPLICATION_SESSION_DAYS
    )


def authorization_expiration():

    return now() + timedelta(
        seconds=AUTHORIZATION_EXPIRATION_SECONDS
    )


# =========================================================
# REGISTERED APPLICATION DEVICES
# =========================================================

class ApplicationDevice(db.Model):

    __tablename__ = 'guardian_application_device'

    id = db.Column(

        db.String(32),

        primary_key=True,

        default=generate_id

    )

    customer_id = db.Column(

        db.String(32),

        db.ForeignKey('customer_account.id'),

        nullable=False,

        index=True

    )

    fingerprint = db.Column(

        db.String(64),

        nullable=False

    )

    name = db.Column(

        db.String(150),

        nullable=False

    )

    platform = db.Column(

        db.String(50),

        nullable=False

    )

    enabled = db.Column(

        db.Boolean,

        nullable=False,

        default=True,

        server_default=text('true')

    )

    created = db.Column(

        db.DateTime,

        nullable=False,

        default=now

    )

    last_seen = db.Column(

        db.DateTime,

        nullable=False,

        default=now

    )

    __table_args__ = (

        db.UniqueConstraint(

            'customer_id',

            'fingerprint',

            name='uq_guardian_application_device'

        ),

    )


# =========================================================
# APPLICATION AUTHENTICATION SESSIONS
# =========================================================

class ApplicationSession(db.Model):

    __tablename__ = 'guardian_application_session'

    id = db.Column(

        db.String(32),

        primary_key=True,

        default=generate_id

    )

    customer_id = db.Column(

        db.String(32),

        db.ForeignKey('customer_account.id'),

        nullable=False,

        index=True

    )

    device_id = db.Column(

        db.String(32),

        db.ForeignKey('guardian_application_device.id'),

        nullable=False,

        index=True

    )

    product = db.Column(

        db.String(80),

        db.ForeignKey('product.slug'),

        nullable=False,

        index=True

    )

    token_hash = db.Column(

        db.String(64),

        nullable=False,

        unique=True

    )

    application_version = db.Column(

        db.String(50),

        nullable=False

    )

    created = db.Column(

        db.DateTime,

        nullable=False,

        default=now

    )

    expires = db.Column(

        db.DateTime,

        nullable=False,

        default=application_session_expiration,

        index=True

    )

    last_heartbeat = db.Column(

        db.DateTime

    )

    last_verified = db.Column(

        db.DateTime

    )

    revoked = db.Column(

        db.Boolean,

        nullable=False,

        default=False,

        server_default=text('false')

    )

    revoked_at = db.Column(

        db.DateTime

    )

    revoked_reason = db.Column(

        db.String(250)

    )

    __table_args__ = (

        db.Index(

            'uq_guardian_active_device_product_session',

            'customer_id',

            'product',

            'device_id',

            unique=True,

            postgresql_where=text('revoked = false'),
            sqlite_where=text('revoked = false')

        ),

        db.CheckConstraint(

            'expires > created',

            name='ck_application_session_expiration'

        ),

    )

    @property
    def active(self):

        return (

            not self.revoked

            and self.expires > now()

        )

    def revoke(self, reason=None):

        if self.revoked:

            return

        self.revoked = True

        self.revoked_at = now()

        self.revoked_reason = (

            reason or 'Session revoked'

        )[:250]


# =========================================================
# BROWSER-BASED APPLICATION AUTHORIZATION
# =========================================================

class ApplicationAuthorization(db.Model):

    __tablename__ = 'guardian_application_authorization'

    id = db.Column(

        db.String(32),

        primary_key=True,

        default=generate_id

    )

    device_code_hash = db.Column(

        db.String(64),

        nullable=False,

        unique=True

    )

    user_code = db.Column(

        db.String(12),

        nullable=False,

        unique=True

    )

    product = db.Column(

        db.String(80),

        db.ForeignKey('product.slug'),

        nullable=False,

        index=True

    )

    customer_id = db.Column(

        db.String(32),

        db.ForeignKey('customer_account.id'),

        index=True

    )

    device_fingerprint = db.Column(

        db.String(64),

        nullable=False

    )

    device_name = db.Column(

        db.String(150),

        nullable=False

    )

    platform = db.Column(

        db.String(50),

        nullable=False

    )

    application_version = db.Column(

        db.String(50),

        nullable=False

    )

    status = db.Column(

        db.String(20),

        nullable=False,

        default='pending',

        server_default='pending',

        index=True

    )

    created = db.Column(

        db.DateTime,

        nullable=False,

        default=now

    )

    expires = db.Column(

        db.DateTime,

        nullable=False,

        default=authorization_expiration,

        index=True

    )

    approved_at = db.Column(

        db.DateTime

    )

    consumed_at = db.Column(

        db.DateTime

    )

    last_polled = db.Column(

        db.DateTime

    )

    __table_args__ = (

        db.CheckConstraint(

            "status IN ("
            "'pending', "
            "'approved', "
            "'denied', "
            "'expired', "
            "'consumed'"
            ")",

            name='ck_application_authorization_status'

        ),

        db.CheckConstraint(

            'expires > created',

            name='ck_application_authorization_expiration'

        ),

    )

    @property
    def expired(self):

        return self.expires <= now()

    @property
    def pending(self):

        return (

            self.status == 'pending'

            and not self.expired

        )