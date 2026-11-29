import os
import re
import secrets
import smtplib

from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr

from flask import (
    g,
    session,
    request,
    redirect,
    render_template,
    url_for,
    flash,
    abort,
    current_app
)

from werkzeug.security import (
    check_password_hash,
    generate_password_hash
)

from sqlalchemy.exc import IntegrityError

from management import db, limiter

from accounts import (
    Customer,
    CustomerSession,
    CustomerToken,
    Company,
    company_code,
    now,
    digest
)

from account_security import (
    has_2fa,
    security_record,
    verify_factor,
    revoke_sessions,
    revoke_challenges,
    lock_customer
)


# =========================================================
# Pending email changes
# =========================================================

class CustomerEmailChange(db.Model):

    __tablename__ = 'customer_email_change'

    id = db.Column(
        db.String(64),
        primary_key=True
    )

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        unique=True
    )

    email = db.Column(
        db.String(254),
        nullable=False
    )

    expires = db.Column(
        db.DateTime,
        nullable=False
    )


# =========================================================
# Helpers
# =========================================================

def require_customer():

    if not g.customer:
        abort(403)

    return g.customer


def confirm_identity(user):

    password = request.form.get(
        'password',
        ''
    )

    if not 12 <= len(password) <= 256:
        return False

    if (
        not user.enabled
        or not user.verified
        or user.password == '!'
    ):
        return False

    if not check_password_hash(
        user.password,
        password
    ):
        return False

    if has_2fa(user.id):

        code = request.form.get(
            'code',
            ''
        ).strip()

        if not 1 <= len(code) <= 32:
            return False

        return verify_factor(
            security_record(user.id),
            code
        )

    return True


def send_email(address, subject, body):

    msg = EmailMessage()

    msg['From'] = formataddr((
        'Guardian Development',
        os.environ['SMTP_FROM']
    ))

    msg['To'] = address
    msg['Subject'] = subject

    msg.set_content(body)

    with smtplib.SMTP_SSL(
        os.environ['SMTP_HOST'],
        int(os.getenv('SMTP_PORT', '465')),
        timeout=15
    ) as smtp:

        smtp.login(
            os.environ['SMTP_USERNAME'],
            os.environ['SMTP_PASSWORD']
        )

        smtp.send_message(msg)


# =========================================================
# Account settings routes
# =========================================================

def register_settings(accounts):

    # -----------------------------------------------------
    # Settings overview
    # -----------------------------------------------------

    @accounts.get('/settings')
    def settings():

        user = require_customer()

        company = None
        code = None

        if user.company_id:

            company = db.session.get(
                Company,
                user.company_id
            )

            code = company_code(company.id)

            db.session.commit()

        pending = CustomerEmailChange.query.filter_by(
            customer_id=user.id
        ).first()

        if pending and pending.expires <= now():
            pending = None

        return render_template(
            'customer_settings.html',
            u=user,
            company=company,
            code=code,
            two_factor_enabled=has_2fa(user.id),
            pending=pending
        )


    # -----------------------------------------------------
    # Personal profile editing
    # -----------------------------------------------------

    @accounts.post('/settings/profile')
    @limiter.limit('10 per minute')
    def settings_profile():

        user = lock_customer(
            require_customer().id
        )

        if user.company_id:
            abort(403)

        name = request.form.get(
            'name',
            ''
        ).strip()

        username = request.form.get(
            'username',
            ''
        ).strip().lower()

        if (
            not 1 <= len(name) <= 150
            or not re.fullmatch(
                r'[a-z0-9_.-]{3,80}',
                username
            )
        ):

            flash('Invalid name or username.')

            return redirect(
                url_for('accounts.settings')
            )

        user.name = name
        user.username = username

        try:

            db.session.commit()

        except IntegrityError:

            db.session.rollback()

            flash('That username is already in use.')

            return redirect(
                url_for('accounts.settings')
            )

        flash('Account information updated.')

        return redirect(
            url_for('accounts.settings')
        )


    # -----------------------------------------------------
    # Change password
    # -----------------------------------------------------

    @accounts.route(
        '/settings/password',
        methods=['GET', 'POST']
    )
    @limiter.limit('5 per minute')
    def settings_password():

        user = require_customer()

        if request.method == 'POST':

            user = lock_customer(user.id)

            password = request.form.get(
                'new_password',
                ''
            )

            confirmation = request.form.get(
                'confirm_password',
                ''
            )

            if (
                not 12 <= len(password) <= 256
                or password != confirmation
            ):

                flash(
                    'Passwords must match and contain '
                    '12–256 characters.'
                )

            elif not confirm_identity(user):

                flash(
                    'Incorrect password or '
                    'authentication code.'
                )

            else:

                user.password = generate_password_hash(
                    password
                )

                revoke_sessions(
                    user.id,
                    keep_current=True
                )

                revoke_challenges(user.id)

                CustomerToken.query.filter_by(
                    customer_id=user.id
                ).delete()

                CustomerEmailChange.query.filter_by(
                    customer_id=user.id
                ).delete()

                db.session.commit()

                flash(
                    'Password changed. '
                    'Other sessions have been revoked.'
                )

                return redirect(
                    url_for('accounts.settings')
                )

        return render_template(
            'customer_password.html',
            u=user,
            two_factor_enabled=has_2fa(user.id)
        )


    # -----------------------------------------------------
    # Request email change
    # -----------------------------------------------------

    @accounts.post('/settings/email')
    @limiter.limit('3 per minute; 10 per hour')
    def settings_email():

        user = lock_customer(
            require_customer().id
        )

        if user.company_id:
            abort(403)

        email = request.form.get(
            'email',
            ''
        ).strip().lower()

        if (
            len(email) > 254
            or not re.fullmatch(
                r'[^\s@]+@[^\s@]+\.[^\s@]+',
                email
            )
            or email == user.email
        ):

            flash('Enter a valid new email address.')

            return redirect(
                url_for('accounts.settings')
            )

        if not confirm_identity(user):

            flash(
                'Incorrect password or '
                'authentication code.'
            )

            return redirect(
                url_for('accounts.settings')
            )

        if Customer.query.filter_by(
            email=email
        ).first():

            flash('That email address is unavailable.')

            return redirect(
                url_for('accounts.settings')
            )

        CustomerEmailChange.query.filter_by(
            customer_id=user.id
        ).delete()

        raw = secrets.token_urlsafe(32)

        db.session.add(
            CustomerEmailChange(
                id=digest(raw),
                customer_id=user.id,
                email=email,
                expires=now() + timedelta(hours=1)
            )
        )

        db.session.commit()

        link = (
            os.environ['CUSTOMER_PUBLIC_URL'].rstrip('/')
            + url_for(
                'accounts.settings_email_confirm',
                raw=raw
            )
        )

        try:

            send_email(
                email,
                'Confirm your new Guardian email address',
                (
                    f'Hello {user.name},\n\n'
                    'Please confirm your new email address:\n\n'
                    f'{link}\n\n'
                    'This link expires in one hour.\n\n'
                    'Guardian Development'
                )
            )

        except Exception:

            current_app.logger.exception(
                'Email change delivery failed'
            )

            flash(
                'Verification email could not be sent. '
                'Your current email remains unchanged.'
            )

        else:

            flash(
                'Verification email sent. '
                'Your current email remains active '
                'until the new address is verified.'
            )

            try:

                send_email(
                    user.email,
                    'Guardian email change requested',
                    (
                        'An email address change was requested '
                        'for your Guardian account.\n\n'
                        'If this was not you, change your '
                        'password and contact support.'
                    )
                )

            except Exception:

                current_app.logger.warning(
                    'Email change notification failed'
                )

        return redirect(
            url_for('accounts.settings')
        )


    # -----------------------------------------------------
    # Confirm email change
    # -----------------------------------------------------

    @accounts.route(
        '/settings/email/confirm/<raw>',
        methods=['GET', 'POST']
    )
    @limiter.limit('5 per minute')
    def settings_email_confirm(raw):

        if len(raw) > 128:
            abort(404)

        record = db.session.get(
            CustomerEmailChange,
            digest(raw)
        )

        if not record or record.expires <= now():
            abort(404)

        if request.method == 'POST':

            user = lock_customer(
                require_customer().id
            )

            record = CustomerEmailChange.query.filter_by(
                id=digest(raw)
            ).populate_existing().with_for_update().first()

            if (
                not record
                or record.expires <= now()
                or record.customer_id != user.id
                or user.company_id
            ):
                abort(403)

            if not confirm_identity(user):

                flash(
                    'Incorrect password or '
                    'authentication code.'
                )

            else:

                user.email = record.email

                db.session.delete(record)

                revoke_sessions(
                    user.id,
                    keep_current=True
                )

                revoke_challenges(user.id)

                CustomerToken.query.filter_by(
                    customer_id=user.id
                ).delete()

                try:

                    db.session.commit()

                except IntegrityError:

                    db.session.rollback()

                    flash(
                        'That email address is unavailable.'
                    )

                else:

                    flash('Email address updated.')

                    return redirect(
                        url_for('accounts.settings')
                    )

        user = g.customer

        if not user or user.id != record.customer_id:

            flash(
                'Sign into your existing account, '
                'then reopen your verification link.'
            )

            return redirect(
                url_for('accounts.signin')
            )

        return render_template(
            'customer_email_confirm.html',
            u=user,
            pending=record,
            two_factor_enabled=has_2fa(user.id)
        )


    # -----------------------------------------------------
    # Cancel pending email change
    # -----------------------------------------------------

    @accounts.post('/settings/email/cancel')
    def settings_email_cancel():

        user = lock_customer(
            require_customer().id
        )

        CustomerEmailChange.query.filter_by(
            customer_id=user.id
        ).delete()

        db.session.commit()

        flash('Pending email change cancelled.')

        return redirect(
            url_for('accounts.settings')
        )


    # -----------------------------------------------------
    # Session management
    # -----------------------------------------------------

    @accounts.get('/settings/sessions')
    def settings_sessions():

        user = require_customer()

        sessions = CustomerSession.query.filter(
            CustomerSession.customer_id == user.id,
            CustomerSession.expires > now()
        ).order_by(
            CustomerSession.expires.desc()
        ).all()

        raw = session.get(
            'customer_session',
            ''
        )

        return render_template(
            'customer_sessions.html',
            u=user,
            sessions=sessions,
            current_session=digest(raw)
        )


    @accounts.post('/settings/sessions/revoke')
    @limiter.limit('10 per minute')
    def settings_sessions_revoke():

        user = lock_customer(
            require_customer().id
        )

        if not confirm_identity(user):

            flash(
                'Incorrect password or '
                'authentication code.'
            )

            return redirect(
                url_for('accounts.settings_sessions')
            )

        revoke_sessions(
            user.id,
            keep_current=True
        )

        revoke_challenges(user.id)

        db.session.commit()

        flash('All other sessions have been revoked.')

        return redirect(
            url_for('accounts.settings_sessions')
        )