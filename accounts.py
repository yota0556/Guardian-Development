import os
import secrets
import hashlib
import re
import smtplib

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from captcha import verify_turnstile
from flask import jsonify
from sqlalchemy import or_

from flask import (
    Blueprint,
    request,
    render_template,
    redirect,
    url_for,
    session,
    flash,
    abort,
    g,
    current_app
)

from legal import (
    LegalAcceptanceError,
    legal_acceptance_enabled,
    registration_legal_documents,
    validate_registration_acceptance,
    record_customer_acceptance,
    record_company_acceptance
)

from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)

from sqlalchemy.exc import IntegrityError
from management import db, limiter


accounts = Blueprint(
    'accounts',
    __name__,
    url_prefix='/account'
)

@accounts.context_processor
def turnstile_context():

    return {
        'turnstile_site_key': os.getenv(
            'TURNSTILE_SITE_KEY', ''
        )
    }


# =========================================================
# Database models
# =========================================================

def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

def account_available(user, require_verified=True):

    from customer_admin import account_available as check

    return check(
        user,
        require_verified=require_verified
    )


class Company(db.Model):

    __tablename__ = 'customer_company'

    id = db.Column(
        db.String(32),
        primary_key=True,
        default=lambda: secrets.token_hex(16)
    )

    name = db.Column(
        db.String(150),
        nullable=False
    )


class CompanyCode(db.Model):

    __tablename__ = 'customer_company_code'

    company_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_company.id'),
        primary_key=True
    )

    code = db.Column(
        db.String(6),
        unique=True,
        nullable=False
    )


class CompanyAudit(db.Model):

    __tablename__ = 'customer_company_audit'

    id = db.Column(db.Integer, primary_key=True)

    company_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_company.id'),
        nullable=False,
        index=True
    )

    actor_id = db.Column(
        db.String(32),
        nullable=False
    )

    action = db.Column(
        db.String(500),
        nullable=False
    )

    created = db.Column(
        db.DateTime,
        default=now,
        nullable=False
    )


class Customer(db.Model):

    __tablename__ = 'customer_account'

    id = db.Column(
        db.String(32),
        primary_key=True,
        default=lambda: secrets.token_hex(16)
    )

    scope = db.Column(
        db.String(32),
        nullable=False,
        default='personal'
    )

    company_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_company.id')
    )

    username = db.Column(db.String(80), nullable=False)

    email = db.Column(
        db.String(254),
        nullable=False,
        unique=True
    )

    name = db.Column(db.String(150), nullable=False)

    password = db.Column(db.String(300), nullable=False)

    role = db.Column(
        db.String(20),
        nullable=False,
        default='member'
    )

    verified = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    enabled = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    __table_args__ = (
        db.UniqueConstraint('scope', 'username'),

        db.CheckConstraint(
            "(company_id IS NULL "
            "AND scope = 'personal' "
            "AND role = 'member') "
            "OR "
            "(company_id IS NOT NULL "
            "AND scope = company_id "
            "AND role IN ('owner','admin','member'))"
        ),
    )


class CustomerSession(db.Model):

    __tablename__ = 'customer_session'

    id = db.Column(db.String(64), primary_key=True)

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        index=True
    )

    expires = db.Column(db.DateTime, nullable=False)


class CustomerToken(db.Model):

    __tablename__ = 'customer_token'

    id = db.Column(db.String(64), primary_key=True)

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        index=True
    )

    purpose = db.Column(db.String(20), nullable=False)

    expires = db.Column(db.DateTime, nullable=False)


# =========================================================
# Company ID generation
# =========================================================

def company_code(company_id):

    row = db.session.get(CompanyCode, company_id)

    if row:
        return row.code

    for _ in range(30):

        try:

            with db.session.begin_nested():

                row = CompanyCode(
                    company_id=company_id,
                    code=str(
                        100000 + secrets.randbelow(900000)
                    )
                )

                db.session.add(row)
                db.session.flush()

            return row.code

        except IntegrityError:

            row = db.session.get(
                CompanyCode,
                company_id
            )

            if row:
                return row.code

    raise RuntimeError('Unable to allocate company ID')


# =========================================================
# Security and email
# =========================================================

def digest(value):

    return hashlib.sha256(
        value.encode()
    ).hexdigest()


def send_link(user, purpose):

    customer_id = user.id

    expected_email = user.email
    expected_password = user.password

    user = Customer.query.filter_by(
        id=customer_id
    ).populate_existing().with_for_update().first()

    if (
        not user
        or not user.enabled
        or user.email != expected_email
        or user.password != expected_password
    ):
        raise ValueError('Account state changed')

    if purpose == 'activate':

        if user.verified or user.password != '!':
            raise ValueError('Account cannot be activated')

    elif purpose == 'verification':

        if user.verified or user.password == '!':
            raise ValueError('Account cannot be verified')

    elif purpose == 'reset':

        if not user.verified or user.password == '!':
            raise ValueError('Account cannot be reset')

    else:

        raise ValueError('Invalid token purpose')

    base = os.environ['CUSTOMER_PUBLIC_URL'].rstrip('/')

    if not base.startswith('https://'):
        raise ValueError('HTTPS public URL required')

    raw = secrets.token_urlsafe(32)

    hours = 24 if purpose == 'activate' else 1

    code = (
        company_code(user.company_id)
        if user.company_id
        else None
    )

    subjects = {
        'activate': 'Activate your Guardian account',
        'verification': 'Verify your Guardian account',
        'reset': 'Reset your Guardian password'
    }

    msg = EmailMessage()

    msg['From'] = formataddr((
        'Guardian Development',
        os.environ['SMTP_FROM']
    ))

    msg['To'] = user.email
    msg['Subject'] = subjects[purpose]

    details = f'Hello {user.name},\n\n'

    if purpose == 'activate':

        details += (
            'Your company has created a Guardian '
            'Development account for you.\n\n'
            'Please use the link below to activate '
            'your account and create your password.\n\n'
        )

    elif purpose == 'verification':

        details += (
            'Welcome to Guardian Development!\n\n'
            'Please verify your email address using '
            'the link below.\n\n'
        )

    else:

        details += (
            'A password reset has been requested '
            'for your Guardian account.\n\n'
        )

    if code:

        company = db.session.get(
            Company,
            user.company_id
        )

        details += (
            f'Company: {company.name}\n'
            f'Company ID: {code}\n'
            f'Username: {user.username}\n\n'
        )

    link = base + url_for(
        'accounts.token',
        raw=raw
    )

    details += (
        f'{link}\n\n'
        f'This link expires in {hours} hour(s).\n\n'
        'If you did not request this email, '
        'you can safely ignore it.\n\n'
        'Guardian Development'
    )

    msg.set_content(details)

    db.session.add(
        CustomerToken(
            id=digest(raw),
            customer_id=user.id,
            purpose=purpose,
            expires=now() + timedelta(hours=hours)
        )
    )

    db.session.commit()

    try:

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

    except Exception:

        CustomerToken.query.filter_by(
            id=digest(raw)
        ).delete()

        db.session.commit()

        raise


def try_send(user, purpose):

    try:

        send_link(user, purpose)

    except Exception as exc:

        db.session.rollback()

        current_app.logger.error(
            'Customer email delivery failed: %s',
            type(exc).__name__
        )

        return False

    return True


# =========================================================
# Session management
# =========================================================

@accounts.before_request
def load():

    g.customer = None

    raw = session.get('customer_session')
    scoped = session.get('tsp_billing_scope')

    # The exchange validates its own one-use ticket and existing cookie. An
    # expired billing-only cookie must not prevent a fresh native handoff.
    if request.endpoint == 'accounts.tsp_billing_exchange':
        return

    if not raw:
        if scoped:
            session.pop('tsp_billing_scope', None)
            abort(401, description='Return to TSP and reopen Manage Subscription.')
        return

    customer_session = db.session.get(
        CustomerSession,
        digest(raw)
    )

    if (
        customer_session
        and customer_session.expires > now()
    ):

        user = db.session.get(
            Customer,
            customer_session.customer_id
        )

        if account_available(user):
            if scoped:
                from tsp_billing_handoff import check_scope
                restricted = check_scope(user, customer_session)
                if restricted is not None:
                    return restricted
            g.customer = user
            return

    session.pop('customer_session', None)
    if scoped:
        session.pop('tsp_billing_scope', None)
        abort(401, description='Billing session expired. Return to TSP and reopen Manage Subscription.')


@accounts.after_request
def no_cache(response):

    response.headers['Cache-Control'] = 'no-store'

    return response


# =========================================================
# Customer registration
# =========================================================

@accounts.route('/register', methods=['GET', 'POST'])
@limiter.limit('5 per minute; 30 per hour')
def register():

    def render_registration(status=200):

        enabled = legal_acceptance_enabled()

        documents = []

        legal_unavailable = False

        if enabled:

            try:

                documents = registration_legal_documents()

                legal_unavailable = not bool(documents)

            except LegalAcceptanceError:

                legal_unavailable = True

        return render_template(
            'customer_register.html',
            legal_acceptance_enabled=enabled,
            legal_documents=documents,
            legal_unavailable=legal_unavailable
        ), status

    if request.method == 'POST':

        if not verify_turnstile('register'):

            flash(
                'Security verification failed. '
                'Please try again.'
            )

            return render_registration(400)

        form = request.form

        username = form.get(
            'username', ''
        ).strip().lower()

        email = form.get(
            'email', ''
        ).strip().lower()

        name = form.get(
            'name', ''
        ).strip()

        password = form.get(
            'password', ''
        )

        company_name = form.get(
            'company', ''
        ).strip()

        # Report the actual invalid fields; a username or email error
        # must never be presented as a password-length error.
        errors = []

        if not re.fullmatch(r'[a-z0-9_.-]{3,80}', username):
            errors.append(
                'Username must be 3–80 characters and contain only '
                'letters, numbers, underscores, periods or hyphens (no spaces).'
            )

        if (not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email)
                or len(email) > 254):
            errors.append('Enter a valid email address (up to 254 characters).')

        if not 1 <= len(name) <= 150:
            errors.append('Full name must be 1–150 characters.')

        if not 12 <= len(password) <= 256:
            errors.append('Password must be 12–256 characters.')

        if len(company_name) > 150:
            errors.append('Company name must be no more than 150 characters.')

        if errors:
            for error in errors:
                flash(error)
            return render_registration(400)

        company = None

        try:

            documents = validate_registration_acceptance(
                form
            )

            if company_name:

                company = Company(
                    name=company_name
                )

                db.session.add(company)
                db.session.flush()

                company_code(company.id)

            user = Customer(
                username=username,
                email=email,
                name=name,
                password=generate_password_hash(password),
                scope=company.id if company else 'personal',
                company_id=company.id if company else None,
                role='owner' if company else 'member'
            )

            db.session.add(user)

            # Generate the customer ID before creating
            # associated legal acceptance records.

            db.session.flush()

            if documents:

                record_customer_acceptance(
                    customer=user,
                    documents=documents,
                    source=(
                        'company_registration'
                        if company
                        else 'registration'
                    )
                )

                if company:

                    record_company_acceptance(
                        customer=user,
                        documents=documents
                    )

            # Account creation and legal acceptance
            # are committed together.

            db.session.commit()

        except LegalAcceptanceError as exc:

            db.session.rollback()

            flash(str(exc))

            return render_registration(400)

        except IntegrityError:

            db.session.rollback()

            flash(
                'Unable to register with these details.'
            )

            return render_registration(400)

        if try_send(user, 'verification'):

            flash(
                'Check your email to verify your account.'
            )

        else:

            flash(
                'Your account was created, but the '
                'verification email could not be sent. '
                'Please use the resend option.'
            )

        return redirect(
            url_for('accounts.signin')
        )

    return render_registration()


# =========================================================
# Sign in
# =========================================================

@accounts.route('/login', methods=['GET', 'POST'])
@limiter.limit('5 per minute; 30 per hour')
def signin():

    from account_security import begin_login

    if request.method == 'POST':

        scope = request.form.get(
            'company_id',
            ''
        ).strip().lower() or 'personal'

        identity = request.form.get(
            'identity',
            ''
        ).strip().lower()

        password = request.form.get(
            'password',
            ''
        )

        if re.fullmatch(r'[0-9]{6}', scope):

            code = CompanyCode.query.filter_by(
                code=scope
            ).first()

            if code:
                scope = code.company_id

        user = Customer.query.filter_by(
            scope=scope
        ).filter(
            db.or_(
                Customer.username == identity,
                Customer.email == identity
            )
        ).with_for_update().first()

        if (
            account_available(user)
            and user.password != '!'
            and len(password) <= 256
            and check_password_hash(
                user.password,
                password
            )
        ):

            return begin_login(user)

        flash(
            'Invalid credentials or account unavailable. '
            'Verify your email before signing in.'
        )

    return render_template(
        'customer_login.html'
    )


# =========================================================
# Password recovery and verification
# =========================================================

@accounts.route('/recover', methods=['GET', 'POST'])
@limiter.limit('3 per hour; 10 per day', methods=['POST'])
def recover():

    if request.method == 'POST':

        if not verify_turnstile('recover'):

            flash(
                'Security verification failed. '
                'Please try again.'
            )

            return render_template(
                'customer_recover.html'
            ), 400

        email = request.form.get(
            'email', ''
        ).strip().lower()

        user = Customer.query.filter_by(
            email=email,
            enabled=True
        ).first()

        if user:

            if user.verified:

                purpose = 'reset'

            elif user.password == '!':

                purpose = 'activate'

            else:

                purpose = 'verification'

            try_send(user, purpose)

        flash(
            'If the account is eligible, '
            'an email will be sent.'
        )

        return redirect(url_for('accounts.signin'))

    return render_template('customer_recover.html')


@accounts.route('/token/<raw>', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
def token(raw):

    if len(raw) > 128:
        abort(404)

    token_id = digest(raw)

    record = db.session.get(CustomerToken, token_id)

    if not record or record.expires <= now():
        abort(404)

    if request.method == 'POST':

        # Lock the account first to serialize security changes.

        user = Customer.query.filter_by(
            id=record.customer_id
        ).with_for_update().first()

        if not account_available(
            user,
            require_verified=False
        ):
            abort(404)

        record = CustomerToken.query.filter_by(
            id=token_id
        ).populate_existing().with_for_update().first()

        if not record or record.expires <= now():
            abort(404)

        if record.purpose not in (
            'reset',
            'verification',
            'activate'
        ):
            abort(404)

        if record.purpose == 'activate':

            if user.verified or user.password != '!':
                abort(404)

        if record.purpose == 'verification':

            if user.password == '!':
                abort(404)

        if record.purpose == 'reset':

            if not user.verified:
                abort(404)

        if record.purpose in ('reset', 'activate'):

            password = request.form.get('password', '')

            if not 12 <= len(password) <= 256:
                abort(400)

            user.password = generate_password_hash(
                password
            )

            if record.purpose == 'activate':
                user.verified = True

            from account_security import (
                revoke_sessions,
                revoke_challenges
            )

            revoke_sessions(
                user.id,
                reason=(
                    'Account activated'
                    if record.purpose == 'activate'
                    else 'Account password reset'
                )
            )

            revoke_challenges(user.id)

        else:

            user.verified = True

        CustomerToken.query.filter_by(
            customer_id=user.id
        ).delete()

        db.session.commit()

        flash('Account updated. Please sign in.')

        return redirect(url_for('accounts.signin'))

    user = db.session.get(
        Customer,
        record.customer_id
    )

    if not account_available(
        user,
        require_verified=False
    ):
        abort(404)

    return render_template(
        'customer_token.html',
        purpose=record.purpose
    )


# =========================================================
# Customer dashboard
# =========================================================

@accounts.get('/')
def dashboard():

    if not g.customer:
        return redirect(url_for('accounts.signin'))

    company = None
    code = None

    if g.customer.company_id:

        company = db.session.get(
            Company,
            g.customer.company_id
        )

        code = company_code(company.id)

        db.session.commit()

    from licensing import library, entitlements
    return render_template(
        'customer_dashboard.html',
        software=library(g.customer),
        license_count=len(entitlements(g.customer)),
        u=g.customer,
        company=company,
        code=code
    )


@accounts.post('/logout')
def logout():

    scoped = session.pop('tsp_billing_scope', None)
    for key in ('logistics_checkout_context', 'logistics_browser_login', 'logistics_purchase_login', 'logistics_legal_return', 'enroute_sso_ticket'):
        session.pop(key, None)
    raw = session.pop('customer_session', None)

    if raw:

        CustomerSession.query.filter_by(
            id=digest(raw)
        ).delete()

        db.session.commit()

    if scoped:
        from logistics_signup import app_url, safe_response
        return safe_response(redirect(app_url('tsp', 'cancelled'), 303))
    return redirect(url_for('accounts.signin'))


# =========================================================
# Company permissions
# =========================================================

def company_admin():

    if not g.customer:
        abort(403)

    user = Customer.query.filter_by(
        id=g.customer.id
    ).populate_existing().with_for_update().first()

    if (
        not account_available(user)
        or not user.company_id
        or user.role not in ('owner', 'admin')
    ):
        abort(403)

    raw = session.get('customer_session')

    if not raw:
        abort(403)

    active_session = CustomerSession.query.filter_by(
        id=digest(raw),
        customer_id=user.id
    ).populate_existing().first()

    if (
        not active_session
        or active_session.expires <= now()
    ):
        abort(403)

    g.customer = user

    return user


def log_company(actor, action):

    db.session.add(
        CompanyAudit(
            company_id=actor.company_id,
            actor_id=actor.id,
            action=action
        )
    )


def employee_target(actor, uid):

    target = Customer.query.filter_by(
        id=uid,
        company_id=actor.company_id
    ).populate_existing().with_for_update().first_or_404()

    if target.id == actor.id:
        abort(403)

    if target.role == 'owner':
        abort(403)

    if actor.role == 'admin' and target.role != 'member':
        abort(403)

    return target


# =========================================================
# Company dashboard
# =========================================================

@accounts.get('/company')
def company_dashboard():

    actor = company_admin()

    company = db.session.get(
        Company,
        actor.company_id
    )

    code = company_code(company.id)

    db.session.commit()

    # Search and filter parameters

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    role_filter = request.args.get(
        'role', 'all'
    )

    status_filter = request.args.get(
        'status', 'all'
    )

    page = max(
        1,
        request.args.get('page', 1, type=int)
    )

    per_page = request.args.get(
        'per_page', 10, type=int
    )

    # Validate filter parameters

    if per_page not in (10, 25, 50, 100):
        per_page = 10

    if role_filter not in (
        'all', 'owner', 'admin', 'member'
    ):
        role_filter = 'all'

    if status_filter not in (
        'all', 'active', 'pending', 'disabled'
    ):
        status_filter = 'all'

    # Company-scoped base query

    base_query = Customer.query.filter_by(
        company_id=company.id
    )

    # Company-wide statistics

    stats = {
        'total': base_query.count(),

        'active': base_query.filter_by(
            enabled=True,
            verified=True
        ).count(),

        'pending': base_query.filter_by(
            enabled=True,
            verified=False
        ).count(),

        'disabled': base_query.filter_by(
            enabled=False
        ).count()
    }

    # Employee search

    employee_query = base_query

    if search:

        # Escape SQL wildcard characters so they
        # are treated as literal search characters.

        escaped_search = (
            search
            .replace('\\', '\\\\')
            .replace('%', '\\%')
            .replace('_', '\\_')
        )

        pattern = f'%{escaped_search}%'

        employee_query = employee_query.filter(
            db.or_(
                Customer.name.ilike(
                    pattern, escape='\\'
                ),
                Customer.username.ilike(
                    pattern, escape='\\'
                ),
                Customer.email.ilike(
                    pattern, escape='\\'
                )
            )
        )

    # Role filtering

    if role_filter != 'all':

        employee_query = employee_query.filter_by(
            role=role_filter
        )

    # Account status filtering

    if status_filter == 'active':

        employee_query = employee_query.filter_by(
            enabled=True,
            verified=True
        )

    elif status_filter == 'pending':

        employee_query = employee_query.filter_by(
            enabled=True,
            verified=False
        )

    elif status_filter == 'disabled':

        employee_query = employee_query.filter_by(
            enabled=False
        )

    # Employee pagination

    employee_query = employee_query.order_by(
        db.func.lower(Customer.name),
        Customer.id
    )

    pagination = employee_query.paginate(
        page=page,
        per_page=per_page,
        max_per_page=100,
        error_out=False
    )

    # Redirect invalid page numbers

    if page > max(1, pagination.pages):

        return redirect(
            url_for(
                'accounts.company_dashboard',
                q=search,
                role=role_filter,
                status=status_filter,
                per_page=per_page,
                page=max(1, pagination.pages)
            )
        )

    # Company audit history

    logs = CompanyAudit.query.filter_by(
        company_id=company.id
    ).order_by(
        CompanyAudit.id.desc()
    ).limit(50).all()

    # Resolve audit actor names independently
    # of the currently displayed employee page.

    actor_ids = {
        log.actor_id
        for log in logs
        if log.actor_id
    }

    audit_actors = {}

    if actor_ids:

        audit_users = base_query.filter(
            Customer.id.in_(actor_ids)
        ).with_entities(
            Customer.id,
            Customer.name
        ).all()

        audit_actors = {
            user_id: name
            for user_id, name in audit_users
        }

    return render_template(
        'customer_company.html',
        actor=actor,
        company=company,
        code=code,
        employees=pagination.items,
        pagination=pagination,
        stats=stats,
        search=search,
        role_filter=role_filter,
        status_filter=status_filter,
        per_page=per_page,
        logs=logs,
        audit_actors=audit_actors
    )


# =========================================================
# Create and edit employees
# =========================================================

@accounts.route(
    '/company/employees/new',
    methods=['GET', 'POST']
)
@accounts.route(
    '/company/employees/<uid>/edit',
    methods=['GET', 'POST']
)
@limiter.limit('20 per minute')
def employee_edit(uid=None):

    actor = company_admin()

    target = employee_target(actor, uid) if uid else None

    if request.method == 'POST':

        name = request.form.get('name', '').strip()

        username = request.form.get(
            'username', ''
        ).strip().lower()

        email = request.form.get(
            'email', ''
        ).strip().lower()

        role = request.form.get('role', 'member')

        if (
            not 1 <= len(name) <= 150
            or not re.fullmatch(
                r'[a-z0-9_.-]{3,80}',
                username
            )
            or len(email) > 254
            or not re.fullmatch(
                r'[^\s@]+@[^\s@]+\.[^\s@]+',
                email
            )
            or role not in ('member', 'admin')
            or (
                role == 'admin'
                and actor.role != 'owner'
            )
        ):

            abort(400)

        new = target is None

        if new:

            target = Customer(
                company_id=actor.company_id,
                scope=actor.company_id,
                password='!',
                verified=False,
                enabled=True
            )

            db.session.add(target)

        changed_email = (
            not new and target.email != email
        )

        if changed_email:

            target.verified = False
            target.password = '!'

            CustomerToken.query.filter_by(
                customer_id=target.id
            ).delete()

        target.name = name
        target.username = username
        target.email = email
        target.role = role

        try:

            db.session.flush()

            if not new:

                from account_security import (
                    revoke_sessions,
                    revoke_challenges
                )

                revoke_sessions(target.id)
                revoke_challenges(target.id)

            action = 'Created' if new else 'Edited'

            log_company(
                actor,
                f'{action} employee {target.id}'
            )

            db.session.commit()

        except IntegrityError:

            db.session.rollback()

            flash('Username or email already in use.')

            return redirect(request.path)

        if new or changed_email:

            if target.enabled and try_send(
                target,
                'activate'
            ):

                flash('Activation email sent.')

            else:

                flash(
                    'Account saved; activation email '
                    'not sent. Resend when enabled.'
                )

        else:

            flash('Employee updated.')

        return redirect(
            url_for('accounts.company_dashboard')
        )

    return render_template(
        'customer_employee.html',
        actor=actor,
        employee=target
    )


# =========================================================
# Employee administrative actions
# =========================================================

@accounts.post('/company/employees/<uid>/<action>')
@limiter.limit('10 per minute')
def employee_action(uid, action):

    actor = company_admin()

    target = employee_target(actor, uid)

    from account_security import (
        revoke_sessions,
        revoke_challenges
    )

    application_revocations = None


    # =====================================================
    # DISABLE EMPLOYEE
    # =====================================================

    if action == 'disable':

        target.enabled = False

        from licensing import (
            Assignment,
            License,
            record
        )

        assignments = (
            Assignment.query
            .filter_by(customer_id=target.id)
            .order_by(Assignment.license_id)
            .all()
        )

        for assignment in assignments:

            lic = (
                License.query
                .filter_by(id=assignment.license_id)
                .with_for_update()
                .one()
            )

            db.session.delete(assignment)

            record(
                lic,
                actor.name,
                'Released seat on employee disable',

                actor_type='company',
                actor_id=actor.id,

                before={
                    'assigned_customer': target.id,
                    'employee_name': target.name
                },

                after={
                    'assigned_customer': None
                },

                reason='Employee account disabled'
            )


        # Revoke website and application sessions.

        application_revocations = revoke_sessions(
            target.id,
            reason='Employee account disabled'
        )


        # Revoke outstanding account tokens.

        CustomerToken.query.filter_by(
            customer_id=uid
        ).delete()


        # Revoke pending two-factor challenges.

        revoke_challenges(target.id)


    # =====================================================
    # ENABLE EMPLOYEE
    # =====================================================

    elif action == 'enable':

        target.enabled = True


    # =====================================================
    # REVOKE EMPLOYEE SESSIONS
    # =====================================================

    elif action == 'sessions':

        application_revocations = revoke_sessions(
            target.id,
            reason='Sessions revoked by company administrator'
        )

        revoke_challenges(target.id)


    # =====================================================
    # ACCOUNT ACTIVATION / PASSWORD RESET
    # =====================================================

    elif action in ('activate', 'reset'):

        if not target.enabled:

            abort(400)

        if action == 'activate' and target.password != '!':

            abort(400)

        if action == 'reset' and not target.verified:

            abort(400)


    else:

        abort(400)


    # =====================================================
    # AUDIT LOGGING
    # =====================================================

    audit_message = f'{action} employee {uid}'

    if application_revocations is not None:

        audit_message += (
            '; website sessions revoked='
            f'{application_revocations["website_sessions"]}'

            '; application sessions revoked='
            f'{application_revocations["application_sessions"]}'

            '; application authorizations denied='
            f'{application_revocations["application_authorizations"]}'
        )

    log_company(
        actor,
        audit_message
    )


    # Commit employee changes, license assignments,
    # application revocations and audit records together.

    db.session.commit()


    # =====================================================
    # SEND ACCOUNT EMAIL
    # =====================================================

    if action in ('activate', 'reset'):

        if try_send(target, action):

            flash('Email sent.')

        else:

            flash('Email delivery failed; try again.')

    else:

        flash('Employee updated.')

    return redirect(
        url_for('accounts.company_dashboard')
    )

@accounts.get('/company/employees/suggestions')
@limiter.limit('120 per minute')
def employee_suggestions():

    actor = company_admin()

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    role_filter = request.args.get(
        'role', 'all'
    )

    status_filter = request.args.get(
        'status', 'all'
    )

    def respond(results):

        response = jsonify(results)

        response.headers['Cache-Control'] = (
            'no-store, private'
        )

        return response

    # Require at least two characters.

    if len(search) < 2:
        return respond([])

    # Restrict all results to the administrator's company.

    query = Customer.query.filter_by(
        company_id=actor.company_id
    )

    # Escape SQL wildcard characters.

    escaped = (
        search
        .replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )

    pattern = f'%{escaped}%'

    query = query.filter(
        or_(
            Customer.name.ilike(
                pattern, escape='\\'
            ),
            Customer.username.ilike(
                pattern, escape='\\'
            ),
            Customer.email.ilike(
                pattern, escape='\\'
            )
        )
    )

    # Apply the existing role filter.

    if role_filter in ('owner', 'admin', 'member'):

        query = query.filter_by(
            role=role_filter
        )

    # Apply the existing status filter.

    if status_filter == 'active':

        query = query.filter_by(
            enabled=True,
            verified=True
        )

    elif status_filter == 'pending':

        query = query.filter_by(
            enabled=True,
            verified=False
        )

    elif status_filter == 'disabled':

        query = query.filter_by(
            enabled=False
        )

    # Limit autocomplete results.

    employees = query.with_entities(
        Customer.name,
        Customer.username,
        Customer.email,
        Customer.role,
        Customer.enabled,
        Customer.verified
    ).order_by(
        db.func.lower(Customer.name),
        Customer.id
    ).limit(8).all()

    results = []

    for employee in employees:

        if not employee.enabled:
            status = 'Disabled'

        elif not employee.verified:
            status = 'Pending activation'

        else:
            status = 'Active'

        results.append({
            'name': employee.name,
            'username': employee.username,
            'email': employee.email,

            'role': (
                'Employee'
                if employee.role == 'member'
                else employee.role.capitalize()
            ),

            'status': status
        })

    return respond(results)

from account_settings import register_settings
from account_security import register_security

register_settings(accounts)
register_security(accounts)

from legal_enforcement import register_legal_enforcement

register_legal_enforcement(accounts)