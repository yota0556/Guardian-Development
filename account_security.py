import os
import io
import re
import time
import base64
import secrets

import pyotp
import qrcode

from datetime import timedelta

from cryptography.fernet import Fernet

from flask import (
    g,
    session,
    request,
    redirect,
    render_template,
    url_for,
    flash,
    abort
)

from werkzeug.security import check_password_hash

from management import db, limiter

from accounts import (
    Customer,
    CustomerSession,
    now,
    digest
)
from accounts import account_available

# =========================================================
# Database models
# =========================================================

class CustomerSecurity(db.Model):

    __tablename__ = 'customer_security'

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        primary_key=True
    )

    secret = db.Column(
        db.Text,
        nullable=False
    )

    enabled = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    last_step = db.Column(
        db.BigInteger,
        nullable=False,
        default=-1
    )


class CustomerRecoveryCode(db.Model):

    __tablename__ = 'customer_recovery_code'

    id = db.Column(
        db.String(64),
        primary_key=True
    )

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        index=True
    )


class CustomerLoginChallenge(db.Model):

    __tablename__ = 'customer_login_challenge'

    id = db.Column(
        db.String(64),
        primary_key=True
    )

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        index=True
    )

    expires = db.Column(
        db.DateTime,
        nullable=False
    )

    attempts = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )


# =========================================================
# Encryption
# =========================================================

def cipher():

    return Fernet(
        os.environ['CUSTOMER_2FA_KEY'].encode()
    )


def encrypt_secret(secret):

    return cipher().encrypt(
        secret.encode()
    ).decode()


def decrypt_secret(secret):

    return cipher().decrypt(
        secret.encode()
    ).decode()


# =========================================================
# Security helpers
# =========================================================

def security_record(customer_id):

    return db.session.get(
        CustomerSecurity,
        customer_id
    )


def has_2fa(customer_id):

    record = security_record(customer_id)

    return bool(record and record.enabled)


def require_customer():

    user = g.customer

    if not account_available(user):
        abort(403)

    return user


def lock_customer(customer_id):

    user = Customer.query.filter_by(
        id=customer_id
    ).populate_existing().with_for_update().first_or_404()

    if not account_available(user):
        abort(403)

    return user


def revoke_sessions(
    customer_id,
    keep_current=False,
    reason='Account security updated'
):

    from application_security import (
        revoke_application_access
    )

    query = CustomerSession.query.filter_by(
        customer_id=customer_id
    )

    raw = session.get('customer_session')

    if keep_current and raw:

        query = query.filter(
            CustomerSession.id != digest(raw)
        )

    website_sessions = query.delete(
        synchronize_session=False
    )

    application_access = revoke_application_access(
        customer_id,
        reason=reason
    )

    return {
        'website_sessions': website_sessions,
        **application_access
    }


def revoke_challenges(customer_id):

    CustomerLoginChallenge.query.filter_by(
        customer_id=customer_id
    ).delete()


# =========================================================
# TOTP verification
# =========================================================

def verify_totp(record, code):

    code = code.strip()

    if not re.fullmatch(r'[0-9]{6}', code):
        return False

    totp = pyotp.TOTP(
        decrypt_secret(record.secret)
    )

    current_step = int(time.time()) // totp.interval

    for step in (
        current_step,
        current_step - 1,
        current_step + 1
    ):

        if step <= record.last_step:
            continue

        expected = totp.generate_otp(step)

        if secrets.compare_digest(expected, code):

            record.last_step = step

            return True

    return False


# =========================================================
# Recovery codes
# =========================================================

def normalize_code(code):

    return code.strip().upper().replace('-', '')


def generate_recovery_codes(customer_id):

    CustomerRecoveryCode.query.filter_by(
        customer_id=customer_id
    ).delete()

    codes = []

    for _ in range(10):

        raw = secrets.token_hex(8).upper()

        formatted = '-'.join(
            raw[i:i + 4]
            for i in range(0, len(raw), 4)
        )

        db.session.add(
            CustomerRecoveryCode(
                id=digest(
                    customer_id + ':' + raw
                ),
                customer_id=customer_id
            )
        )

        codes.append(formatted)

    return codes


def verify_factor(record, code):

    if not record or not record.enabled:
        return False

    if verify_totp(record, code):
        return True

    normalized = normalize_code(code)

    if not re.fullmatch(
        r'[A-F0-9]{16}',
        normalized
    ):
        return False

    code_id = digest(
        record.customer_id + ':' + normalized
    )

    recovery = CustomerRecoveryCode.query.filter_by(
        id=code_id,
        customer_id=record.customer_id
    ).with_for_update().first()

    if not recovery:
        return False

    db.session.delete(recovery)

    return True


# =========================================================
# Authenticated sessions
# =========================================================

def complete_login(user):
    if not account_available(user):
        abort(403)

    old_session = session.pop(
        'customer_session',
        None
    )

    if old_session:

        CustomerSession.query.filter_by(
            id=digest(old_session)
        ).delete()

    session.pop('customer_login_challenge', None)

    raw = secrets.token_urlsafe(32)

    db.session.add(
        CustomerSession(
            id=digest(raw),
            customer_id=user.id,
            expires=now() + timedelta(days=7)
        )
    )

    db.session.commit()

    session['customer_session'] = raw

    from logistics_signup import continue_browser_login, continue_purchase_login
    from enroute_sso import continue_after_login
    continuation = continue_browser_login() or continue_after_login() or continue_purchase_login(user)
    if continuation is not None:
        return continuation

    return redirect(
        url_for('accounts.dashboard')
    )


def begin_login(user):

    # Serialize login with password and security changes.

    user = lock_customer(user.id)

    if not account_available(user):
        abort(403)

    if not has_2fa(user.id):

        return complete_login(user)

    old_session = session.pop(
        'customer_session',
        None
    )

    if old_session:

        CustomerSession.query.filter_by(
            id=digest(old_session)
        ).delete()

    old_challenge = session.pop(
        'customer_login_challenge',
        None
    )

    if old_challenge:

        CustomerLoginChallenge.query.filter_by(
            id=digest(old_challenge)
        ).delete()

    raw = secrets.token_urlsafe(32)

    db.session.add(
        CustomerLoginChallenge(
            id=digest(raw),
            customer_id=user.id,
            expires=now() + timedelta(minutes=5)
        )
    )

    db.session.commit()

    session['customer_login_challenge'] = raw

    return redirect(
        url_for('accounts.two_factor_login')
    )


# =========================================================
# Authenticator QR code
# =========================================================

def make_qr(user, secret):

    label = user.email

    uri = pyotp.TOTP(secret).provisioning_uri(
        name=label,
        issuer_name='Guardian Development'
    )

    image = qrcode.make(uri)

    buffer = io.BytesIO()

    image.save(buffer, format='PNG')

    return base64.b64encode(
        buffer.getvalue()
    ).decode()


# =========================================================
# Register routes
# =========================================================

def register_security(accounts):

    # -----------------------------------------------------
    # Login challenge
    # -----------------------------------------------------

    @accounts.route(
        '/login/2fa',
        methods=['GET', 'POST']
    )
    @limiter.limit('10 per minute; 30 per hour')
    def two_factor_login():

        raw = session.get(
            'customer_login_challenge'
        )

        if not raw:
            return redirect(
                url_for('accounts.signin')
            )

        challenge_id = digest(raw)

        challenge = db.session.get(
            CustomerLoginChallenge,
            challenge_id
        )

        if (
            not challenge
            or challenge.expires <= now()
            or challenge.attempts >= 5
        ):

            session.pop(
                'customer_login_challenge',
                None
            )

            flash(
                'Your login has expired. '
                'Please sign in again.'
            )

            return redirect(
                url_for('accounts.signin')
            )

        user = db.session.get(
            Customer,
            challenge.customer_id
        )

        if not account_available(user):

            db.session.delete(challenge)
            db.session.commit()

            session.pop(
                'customer_login_challenge',
                None
            )

            flash('Unable to complete sign in.')

            return redirect(
                url_for('accounts.signin')
            )

        if request.method == 'POST':

            user = lock_customer(
                challenge.customer_id
            )

            challenge = CustomerLoginChallenge.query.filter_by(
                id=challenge_id
            ).populate_existing().with_for_update().first()

            if (
                not challenge
                or challenge.expires <= now()
                or challenge.attempts >= 5
                or not account_available(user)
            ):
                abort(403)

            record = security_record(user.id)

            code = request.form.get(
                'code',
                ''
            ).strip()

            if verify_factor(record, code):

                db.session.delete(challenge)

                return complete_login(user)

            challenge.attempts += 1

            db.session.commit()

            flash('Invalid authentication code.')

        return render_template(
            'customer_2fa_login.html'
        )


    # -----------------------------------------------------
    # 2FA management
    # -----------------------------------------------------

    @accounts.get('/settings/2fa')
    def two_factor():

        user = require_customer()

        remaining = CustomerRecoveryCode.query.filter_by(
            customer_id=user.id
        ).count()

        return render_template(
            'customer_2fa.html',
            u=user,
            enabled=has_2fa(user.id),
            remaining=remaining
        )


    # -----------------------------------------------------
    # Begin 2FA setup
    # -----------------------------------------------------

    @accounts.post('/settings/2fa/start')
    @limiter.limit('5 per minute')
    def two_factor_start():

        user = lock_customer(
            require_customer().id
        )

        password = request.form.get(
            'password',
            ''
        )

        if not check_password_hash(
            user.password,
            password
        ):

            flash('Incorrect password.')

            return redirect(
                url_for('accounts.two_factor')
            )

        if has_2fa(user.id):
            abort(400)

        record = security_record(user.id)

        if not record:

            record = CustomerSecurity(
                customer_id=user.id
            )

            db.session.add(record)

        record.secret = encrypt_secret(
            pyotp.random_base32()
        )

        record.enabled = False
        record.last_step = -1

        db.session.commit()

        return redirect(
            url_for('accounts.two_factor_setup')
        )


    # -----------------------------------------------------
    # Confirm 2FA setup
    # -----------------------------------------------------

    @accounts.route(
        '/settings/2fa/setup',
        methods=['GET', 'POST']
    )
    @limiter.limit('10 per minute')
    def two_factor_setup():

        user = require_customer()

        if request.method == 'POST':
            user = lock_customer(user.id)

        record = security_record(user.id)

        if not record or record.enabled:

            return redirect(
                url_for('accounts.two_factor')
            )

        if request.method == 'POST':

            password = request.form.get(
                'password',
                ''
            )

            code = request.form.get(
                'code',
                ''
            )

            if not check_password_hash(
                user.password,
                password
            ):

                flash('Incorrect password.')

            elif verify_totp(record, code):

                record.enabled = True

                codes = generate_recovery_codes(
                    user.id
                )

                revoke_sessions(
                    user.id,
                    keep_current=True
                )

                revoke_challenges(user.id)

                db.session.commit()

                return render_template(
                    'customer_recovery_codes.html',
                    u=user,
                    codes=codes
                )

            else:

                flash('Invalid authentication code.')

        secret = decrypt_secret(record.secret)

        return render_template(
            'customer_2fa_setup.html',
            u=user,
            secret=secret,
            qr=make_qr(user, secret)
        )


    # -----------------------------------------------------
    # Disable 2FA
    # -----------------------------------------------------

    @accounts.post('/settings/2fa/disable')
    @limiter.limit('5 per minute')
    def two_factor_disable():

        user = lock_customer(
            require_customer().id
        )

        record = security_record(user.id)

        password = request.form.get(
            'password',
            ''
        )

        code = request.form.get(
            'code',
            ''
        )

        if (
            not check_password_hash(
                user.password,
                password
            )
            or not verify_factor(record, code)
        ):

            flash('Invalid password or authentication code.')

            return redirect(
                url_for('accounts.two_factor')
            )

        CustomerRecoveryCode.query.filter_by(
            customer_id=user.id
        ).delete()

        db.session.delete(record)

        revoke_sessions(
            user.id,
            keep_current=True
        )

        revoke_challenges(user.id)

        db.session.commit()

        flash('Two-factor authentication disabled.')

        return redirect(
            url_for('accounts.two_factor')
        )


    # -----------------------------------------------------
    # Regenerate recovery codes
    # -----------------------------------------------------

    @accounts.post('/settings/2fa/recovery')
    @limiter.limit('5 per minute')
    def two_factor_recovery():

        user = lock_customer(
            require_customer().id
        )

        record = security_record(user.id)

        password = request.form.get(
            'password',
            ''
        )

        code = request.form.get(
            'code',
            ''
        )

        if (
            not check_password_hash(
                user.password,
                password
            )
            or not verify_factor(record, code)
        ):

            flash('Invalid password or authentication code.')

            return redirect(
                url_for('accounts.two_factor')
            )

        codes = generate_recovery_codes(user.id)

        db.session.commit()

        return render_template(
            'customer_recovery_codes.html',
            u=user,
            codes=codes
        )