import os, re, json, hashlib, secrets, hmac, base64, time
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
import click, boto3, pyotp
from botocore.config import Config
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort, jsonify, session, current_app
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.security import generate_password_hash, check_password_hash
from packaging.version import Version, InvalidVersion
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from binascii import Error as Base64Error
from products import PRODUCTS

db=SQLAlchemy(); admin=Blueprint('admin',__name__,url_prefix='/admin'); api=Blueprint('api',__name__,url_prefix='/api/v1')
login=LoginManager(); csrf=CSRFProtect(); limiter=Limiter(key_func=get_remote_address)
CHANNELS=('stable','beta','development')
def now(): return datetime.now(timezone.utc)
class Admin(UserMixin,db.Model):
    id=db.Column(db.Integer,primary_key=True)
    username=db.Column(db.String(100),unique=True,nullable=False)
    password=db.Column(db.String(300),nullable=False)
    totp=db.Column(db.String(64),nullable=False)
    last_step=db.Column(db.BigInteger,default=-1,nullable=False)
class Product(db.Model):
    slug=db.Column(db.String(80),primary_key=True)
    data=db.Column(db.JSON,nullable=False)
    visible=db.Column(db.Boolean,default=False,nullable=False)
class Release(db.Model):
    id=db.Column(db.Integer,primary_key=True)
    product=db.Column(db.String(80),db.ForeignKey('product.slug'),nullable=False)
    version=db.Column(db.String(80),nullable=False)
    channel=db.Column(db.String(20),nullable=False)
    status=db.Column(db.String(20),default='draft',nullable=False)
    notes=db.Column(db.Text,nullable=False)
    mandatory=db.Column(db.Boolean,default=False,nullable=False)
    object_key=db.Column(db.String(500),unique=True,nullable=False)
    sha256=db.Column(db.String(64),nullable=False)
    size=db.Column(db.BigInteger,nullable=False)
    signature=db.Column(db.Text,nullable=False)
    created=db.Column(db.DateTime(timezone=True),default=now)
    downloads=db.Column(db.Integer,default=0,nullable=False)
    __table_args__=(db.UniqueConstraint('product','version'),)
class Audit(db.Model):
    id=db.Column(db.Integer,primary_key=True)
    actor=db.Column(db.String(100),nullable=False)
    action=db.Column(db.String(500),nullable=False)
    created=db.Column(db.DateTime(timezone=True),default=now)
@login.user_loader
def load_user(uid): return db.session.get(Admin,int(uid))
def audit(action): db.session.add(Audit(actor=current_user.username,action=action))
def catalog(): return {p.slug:p.data for p in Product.query.filter_by(visible=True).all()}
def storage():
    endpoint=os.getenv('R2_ENDPOINT_URL') or f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    return boto3.client('s3',endpoint_url=endpoint,aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'],aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'],region_name='auto',config=Config(signature_version='s3v4'))
def bucket(): return os.environ['R2_BUCKET_NAME']
def manifest(r): return {'product':r.product,'version':r.version,'sha256':r.sha256,'size':r.size,'platform':'windows-x64'}
def canonical(m): return json.dumps(m,sort_keys=True,separators=(',',':')).encode()
def verify(r):
    payload = canonical(manifest(r))
    public_key = os.getenv('RELEASE_PUBLIC_KEY', '').strip()
    current_app.logger.warning('Release verification manifest: %s', payload.decode())
    if not public_key:
        raise ValueError('RELEASE_PUBLIC_KEY is missing on the server.')
    try:
        key_bytes = base64.b64decode(public_key, validate=True)
    except (ValueError, Base64Error) as exc:
        raise ValueError('RELEASE_PUBLIC_KEY is not valid Base64.') from exc
    if len(key_bytes) != 32:
        raise ValueError('RELEASE_PUBLIC_KEY must decode to 32 bytes.')
    current_app.logger.warning('Release verification public key: %s', public_key)
    try:
        signature_bytes = base64.b64decode(r.signature.strip(), validate=True)
    except (ValueError, Base64Error) as exc:
        raise ValueError('Release signature is not valid Base64.') from exc
    if len(signature_bytes) != 64:
        raise ValueError('Release signature must decode to 64 bytes.')
    current_app.logger.warning('Release verification signature: %s', r.signature.strip())
    try:
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature_bytes, payload)
    except InvalidSignature as exc:
        raise ValueError('Signature does not match the public key and release manifest. Check Railway logs.') from exc
    current_app.logger.warning('Release signature verified successfully.')

def version(v):
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?',v): raise ValueError('Use X.Y.Z or X.Y.ZrcN / bN / aN')
    return Version(v)
def init(app):
    uri=os.getenv('DATABASE_URL') or 'sqlite:///guardian.db'
    if uri.startswith('postgres://'): uri='postgresql+psycopg://'+uri[11:]
    elif uri.startswith('postgresql://'): uri='postgresql+psycopg://'+uri[13:]
    production=os.getenv('APP_ENV')=='production' or bool(os.getenv('RAILWAY_ENVIRONMENT'))
    key=os.getenv('SECRET_KEY')
    if production and (not key or not os.getenv('DATABASE_URL') or not os.getenv('REDIS_URL')): raise RuntimeError('Production requires SECRET_KEY, DATABASE_URL and REDIS_URL')
    app.config.update(SECRET_KEY=key or secrets.token_hex(32),SQLALCHEMY_DATABASE_URI=uri,SESSION_COOKIE_SECURE=production,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',MAX_CONTENT_LENGTH=int(os.getenv('MAX_UPLOAD_BYTES',str(512*1024*1024))),RATELIMIT_STORAGE_URI=os.getenv('REDIS_URL') or 'memory://')
    db.init_app(app); Migrate(app,db); login.init_app(app); login.login_view='admin.signin'; csrf.init_app(app); limiter.init_app(app)
    app.register_blueprint(admin); app.register_blueprint(api)
    @app.after_request
    def headers(resp):

        if request.path.startswith(
            ('/admin', '/api/', '/account')
        ):
            resp.headers['Cache-Control'] = 'no-store'

        resp.headers['X-Content-Type-Options'] = 'nosniff'

        resp.headers['X-Frame-Options'] = 'DENY'

        resp.headers['Referrer-Policy'] = 'no-referrer'

        resp.headers['Permissions-Policy'] = (
            'camera=(), '
            'microphone=(), '
            'geolocation=()'
        )

        resp.headers['X-Permitted-Cross-Domain-Policies'] = (
            'none'
        )

        if production:

            resp.headers['Strict-Transport-Security'] = (
                'max-age=31536000'
            )

        return resp
    
    @app.cli.command('seed-products')
    def seed():
        for slug,data in PRODUCTS.items():
            if not db.session.get(Product,slug): db.session.add(Product(slug=slug,data=data,visible=True))
        db.session.commit(); click.echo('Products seeded')
    @app.cli.command('create-admin')
    @click.argument('username')
    @click.password_option()
    def create(username,password):
        if len(password)<10: raise click.ClickException('Use at least 10 characters')
        if Admin.query.first(): raise click.ClickException('Admin already exists')
        secret=pyotp.random_base32(); db.session.add(Admin(username=username,password=generate_password_hash(password),totp=secret)); db.session.commit()
        click.echo('Enter this secret into your authenticator app: '+secret)
    @app.cli.command('init-db')
    def init_db(): db.create_all(); click.echo('Tables created; use migrations for subsequent schema changes')
@admin.route('/login',methods=['GET','POST'])
@limiter.limit('5 per minute; 30 per hour')
def signin():
    if request.method=='POST':
        a=Admin.query.filter_by(username=request.form.get('username','')).first(); code=request.form.get('code',''); step=int(time.time())//30
        if a and check_password_hash(a.password,request.form.get('password','')) and pyotp.TOTP(a.totp).verify(code) and step>a.last_step:
            changed=Admin.query.filter(Admin.id==a.id,Admin.last_step<step).update({'last_step':step}); db.session.commit()
            if changed:
                session.clear(); login_user(a); audit('Signed in'); db.session.commit(); return redirect(url_for('admin.dashboard'))
        flash('Invalid credentials or code. Use a fresh authenticator code.')
    return render_template('admin_login.html')
@admin.post('/logout')
@login_required
def signout(): logout_user(); session.clear(); return redirect(url_for('admin.signin'))
@admin.get('')
@admin.get('/')
@login_required
def dashboard():

    selected_product = request.args.get(
        'product', ''
    ).strip()

    products = Product.query.order_by(
        Product.slug.asc()
    ).all()

    product_downloads = dict(
    db.session.query(
        Release.product,
        db.func.coalesce(
            db.func.sum(Release.downloads), 0
        )
    )
    .group_by(Release.product)
    .all()
)

    # Global dashboard statistics.
    total_releases = Release.query.count()

    total_downloads = db.session.query(
        db.func.coalesce(
            db.func.sum(Release.downloads), 0
        )
    ).scalar()

    published_releases = Release.query.filter_by(
        status='published'
    ).count()

    draft_releases = Release.query.filter_by(
        status='draft'
    ).count()

    withdrawn_releases = Release.query.filter_by(
        status='withdrawn'
    ).count()

    # Only display active and draft releases.
    query = Release.query.filter(
        Release.status.in_(['draft', 'published'])
    )

    # Apply the selected product filter.
    if selected_product:

        if not db.session.get(Product, selected_product):
            abort(404)

        query = query.filter_by(
            product=selected_product
        )

    releases = query.order_by(
        Release.id.desc()
    ).all()

    # Determine the latest published release
    # for each product and channel.
    latest_releases = {}

    for r in Release.query.filter_by(
        status='published'
    ).all():

        key = (r.product, r.channel)

        existing = latest_releases.get(key)

        if (
            existing is None
            or version(r.version) > version(existing.version)
        ):

            latest_releases[key] = r

    latest_release_ids = {
        r.id for r in latest_releases.values()
    }

    # Recent administrative activity.
    logs = Audit.query.order_by(
        Audit.id.desc()
    ).limit(30).all()

    return render_template(
        'admin_dashboard.html',
        products=products,
        releases=releases,
        logs=logs,
        selected_product=selected_product,
        total_releases=total_releases,
        total_downloads=total_downloads,
        published_releases=published_releases,
        draft_releases=draft_releases,
        withdrawn_releases=withdrawn_releases,
        latest_release_ids=latest_release_ids,
        product_downloads=product_downloads
    )

def latest_stable_release(slug):
    releases = Release.query.filter_by(
        product=slug,
        channel='stable',
        status='published'
    ).all()

    return max(
        releases,
        key=lambda r: version(r.version),
        default=None
    )


def public_download_url(release):

    product_names = {
        'tsp': 'TSP',
        'texture-workshop': 'Texture_Workshop'
    }

    filename_prefix = product_names.get(
        release.product,
        release.product.replace('-', '_')
    )

    filename = f'{filename_prefix}_{release.version}.zip'

    return storage().generate_presigned_url(
        'get_object',
        Params={
            'Bucket': bucket(),
            'Key': release.object_key,
            'ResponseContentDisposition':
                f'attachment; filename="{filename}"'
        },
        ExpiresIn=300
    )

@admin.get('/releases/history')
@login_required
def release_history():

    selected_product = request.args.get(
        'product', ''
    ).strip()

    products = Product.query.order_by(
        Product.slug.asc()
    ).all()

    query = Release.query

    if selected_product:

        if not db.session.get(Product, selected_product):
            abort(404)

        query = query.filter_by(
            product=selected_product
        )

    releases = query.order_by(
        Release.id.desc()
    ).all()

    return render_template(
        'admin_release_history.html',
        releases=releases,
        products=products,
        selected_product=selected_product
    )

@admin.route('/products/new',methods=['GET','POST'])
@admin.route('/products/<slug>',methods=['GET','POST'])
@login_required
def edit_product(slug=None):

    p = db.session.get(Product, slug) if slug else None

    if slug and not p:
        abort(404)

    if request.method == 'POST':

        s = slug or request.form['slug']

        if (
            not re.fullmatch('[a-z0-9-]{1,80}', s)
            or (not p and db.session.get(Product, s))
        ):
            abort(400)

        # Preserve existing product configuration.
        data = dict(p.data or {}) if p else {}

        # Update product information.
        data.update({
            k: request.form.get(k, '').strip()
            for k in (
                'name',
                'category',
                'status',
                'mark',
                'tagline',
                'description',
                'url'
            )
        })

        data.setdefault('accent', 'violet')

        # Validate product information.
        if not data['name'] or (
            data['url']
            and not data['url'].startswith('https://')
        ):
            abort(400)

        # Product access configuration.
        access = request.form.get('access', 'licensed').strip()

        if access not in ('free', 'account', 'licensed'):
            abort(400)

        data['access'] = access
        limit = request.form.get('max_active_sessions', 1, type=int)
        if not 1 <= limit <= 100:
            abort(400)
        data['max_active_sessions'] = limit

        # Product features.
        data['features'] = [
            line.split('|', 1)
            for line in request.form.get(
                'features', ''
            ).splitlines()
            if '|' in line
        ]

        from product_media import update_media, media_keys, cleanup
        old_keys = media_keys(p.data) if p else set()
        uploaded = []
        try:
            update_media(data, s, uploaded)
        except Exception:
            cleanup(uploaded)
            raise

        # Create product if necessary.
        if not p:
            p = Product(slug=s)
            db.session.add(p)

        p.data = data
        p.visible = 'visible' in request.form

        audit(f'Saved product {s} (access: {access})')

        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            cleanup(uploaded)
            raise
        cleanup(old_keys - media_keys(data))
        return redirect(url_for('admin.dashboard'))

    return render_template('admin_product.html', p=p)

@admin.post('/products/<slug>/delete')
@login_required
def delete_product(slug):
    from sqlalchemy import select, exists
    from sqlalchemy.exc import SQLAlchemyError
    from product_media import media_keys, cleanup

    if request.form.get('confirm_slug', '').strip() != slug:
        flash('Deletion cancelled: enter the exact product slug.', 'error')
        return redirect(url_for('admin.edit_product', slug=slug))

    try:
        p = db.session.execute(
            select(Product).where(Product.slug == slug).with_for_update()
        ).scalar_one_or_none()
        if p is None:
            abort(404)

        # Include all registered foreign-key references, even historical records.
        blockers = []
        for table in db.metadata.tables.values():
            for fk in table.foreign_keys:
                if fk.target_fullname == 'product.slug':
                    if db.session.execute(select(exists().where(fk.parent == slug))).scalar():
                        blockers.append(table.name)
        if blockers:
            db.session.rollback()
            flash('Product cannot be deleted because it has related records: '
                  + ', '.join(sorted(set(blockers)))
                  + '. Uncheck Public listing and save to hide it instead.', 'error')
            return redirect(url_for('admin.edit_product', slug=slug))

        keys = {key for key in media_keys(p.data or {})
                if key.startswith(f'product-media/{slug}/')}
        db.session.delete(p)
        audit(f'Deleted product {slug}')
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Product deletion failed: %s', slug)
        flash('Product could not be deleted. No product media was removed.', 'error')
        return redirect(url_for('admin.edit_product', slug=slug))

    cleanup(keys)
    flash(f'Product {slug} deleted.', 'success')
    return redirect(url_for('admin.dashboard'))

@admin.route('/releases/new', methods=['GET', 'POST'])
@login_required
def new_release():
    if request.method == 'POST':
        f = request.files.get('package')
        p = request.form.get('product', '').strip()
        v = request.form.get('version', '').strip()
        c = request.form.get('channel', '').strip()
        notes = request.form.get('notes', '').strip()
        signature = request.form.get('signature', '').strip()

        try:
            # Validate product
            if not db.session.get(Product, p):
                raise ValueError(f"Product '{p}' does not exist.")

            # Validate version
            ver = version(v)

            if str(ver) != v:
                raise ValueError(
                    f"Invalid version format. Use '{ver}' instead."
                )

            # Validate release channel
            if c not in CHANNELS:
                raise ValueError(f"Invalid release channel: '{c}'.")

            if c == 'stable' and ver.is_prerelease:
                raise ValueError(
                    "Pre-release versions cannot use the stable channel."
                )

            # Validate uploaded package
            if not f or not f.filename:
                raise ValueError("No release package was uploaded.")

            if not f.filename.lower().endswith('.zip'):
                raise ValueError(
                    f"Release package must be a ZIP file. "
                    f"Received: {f.filename}"
                )

            # Check for duplicate releases
            existing = Release.query.filter_by(
                product=p,
                version=v
            ).first()

            if existing:
                raise ValueError(
                    f"Version {v} already exists for {p}. "
                    f"Channel: {existing.channel}. "
                    f"Status: {existing.status}."
                )

            # Validate release notes and signature
            if not notes:
                raise ValueError("Release notes are required.")

            if not signature:
                raise ValueError("Release signature is required.")

            # Calculate package hash and size
            digest = hashlib.sha256()
            size = 0

            for chunk in iter(
                lambda: f.stream.read(1024 * 1024), b''
            ):
                digest.update(chunk)
                size += len(chunk)

            if not size:
                raise ValueError("The uploaded package is empty.")

            # Create release record
            r = Release(
                product=p,
                version=v,
                channel=c,
                notes=notes,
                mandatory='mandatory' in request.form,
                object_key=f'{p}/{v}/{secrets.token_hex(16)}.zip',
                sha256=digest.hexdigest(),
                size=size,
                signature=signature,
                status='draft'
            )

            # Verify release signature before uploading
            verify(r)

            # Upload package to Cloudflare R2
            f.stream.seek(0)

            try:
                storage().upload_fileobj(
                    f.stream,
                    bucket(),
                    r.object_key,
                    ExtraArgs={
                        'ContentType': 'application/zip'
                    }
                )
            except Exception:
                current_app.logger.exception(
                    "R2 upload failed for %s %s", p, v
                )
                raise ValueError(
                    "Cloudflare R2 upload failed. "
                    "Check the storage configuration and permissions."
                )

            # Save release to database
            db.session.add(r)
            audit(f'Uploaded {p} {v}')
            db.session.commit()

            flash(
                f"Version {v} uploaded successfully as a draft.",
                "success"
            )

            return redirect(url_for('admin.dashboard'))

        except ValueError as e:
            db.session.rollback()

            current_app.logger.warning(
                "Release validation failed: %s", e
            )

            flash(f"Upload failed: {e}", "error")

        except Exception:
            db.session.rollback()

            current_app.logger.exception(
                "Unexpected release upload failure"
            )

            flash(
                "An unexpected error occurred while uploading "
                "the release. Check the server logs.",
                "error"
            )

    return render_template(
        'admin_release.html',
        products=Product.query.all(),
        channels=CHANNELS
    )
@admin.post('/releases/<int:rid>/<action>')
@login_required
def release_action(rid, action):

    r = db.session.get(Release, rid) or abort(404)

    # Determine where to return after the action.
    if request.form.get('return_to') == 'history':

        selected_product = request.form.get(
            'product_filter', ''
        ).strip()

        return_url = url_for(
            'admin.release_history',
            product=selected_product
        )

    else:

        selected_product = request.form.get(
            'product_filter', ''
        ).strip()

        return_url = url_for(
            'admin.dashboard',
            product=selected_product
        )


    # Publish or republish a release.

    if (
        (action == 'publish' and r.status == 'draft')
        or
        (action == 'republish' and r.status == 'withdrawn')
    ):

        try:

            # Validate the release signature.
            verify(r)

            # Confirm the original package still exists.
            package = storage().head_object(
                Bucket=bucket(),
                Key=r.object_key
            )

            # Validate the stored package size.
            if package['ContentLength'] != r.size:
                raise ValueError('Package size mismatch.')

            # Validate the release channel.
            if r.channel not in CHANNELS:
                raise ValueError('Invalid release channel.')

            if (
                r.channel == 'stable'
                and version(r.version).is_prerelease
            ):
                raise ValueError(
                    'Pre-release versions cannot use '
                    'the stable channel.'
                )

        except Exception:

            current_app.logger.exception(
                'Release verification failed for %s %s',
                r.product,
                r.version
            )

            flash(
                'Package verification failed. '
                'The release has not been published.',
                'error'
            )

            return redirect(return_url)

        r.status = 'published'

        message = (
            'republished'
            if action == 'republish'
            else 'published'
        )


    # Withdraw an existing release.

    elif action == 'withdraw' and r.status == 'published':

        r.status = 'withdrawn'

        message = 'withdrawn'


    # Promote a beta release to stable.

    elif (
        action == 'promote'
        and r.status == 'published'
        and r.channel == 'beta'
        and not version(r.version).is_prerelease
    ):

        r.channel = 'stable'

        message = 'promoted to stable'


    # Reject invalid actions.

    else:

        abort(400)


    # Save the action and audit record.

    try:

        audit(f'{action}: {r.product} {r.version}')

        db.session.commit()

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Release action failed for %s %s',
            r.product,
            r.version
        )

        flash(
            'Unable to save the release action.',
            'error'
        )

        return redirect(return_url)


    flash(
        f'{r.product} v{r.version} successfully {message}.',
        'success'
    )

    return redirect(return_url)

@admin.post('/storage-test')
@login_required
def storage_test():
    try: storage().list_objects_v2(Bucket=bucket(),MaxKeys=1); flash('R2 read connection successful.')
    except Exception: flash('R2 connection failed. Check server configuration.')
    return redirect(url_for('admin.dashboard'))
def authorize(product, channel):

    # Import locally to avoid circular imports.
    from application_access import (
        verify_application_access,
        ApplicationAccessError
    )

    product_record = db.session.get(Product, product)

    if not product_record:
        abort(404)

    if channel not in CHANNELS:
        abort(400)

    access = product_record.data.get(
        'access',
        'licensed'
    )

    supplied = request.headers.get(
        'Authorization',
        ''
    )

    # -----------------------------------------------------
    # Guardian-native application authentication
    # -----------------------------------------------------

    guardian_request = (
        product == 'tsp'
        or bool(request.headers.get('X-Guardian-Product'))
        or bool(request.headers.get('X-Guardian-Device'))
    )

    if guardian_request:

        try:

            context = verify_application_access()

            application_session = context['session']

            # Prevent sessions belonging to another
            # Guardian product from accessing this release.
            if application_session.product != product:

                raise ApplicationAccessError(
                    'product_mismatch',
                    'Application session does not match '
                    'the requested product.',
                    403
                )

            # Stable releases are available to authorized
            # application users.
            #
            # Beta and development permissions will be
            # implemented separately.
            if channel != 'stable':

                raise ApplicationAccessError(
                    'channel_not_authorized',
                    'Your account is not authorized for '
                    'this release channel.',
                    403
                )

            return

        except ApplicationAccessError as exc:

            db.session.rollback()

            abort(exc.status)

        except Exception:

            db.session.rollback()

            current_app.logger.exception(
                'Guardian update authorization failed '
                'for %s (%s)',
                product,
                channel
            )

            abort(503)

    # -----------------------------------------------------
    # Public stable releases for other free products
    # -----------------------------------------------------

    if access == 'free' and channel == 'stable':
        return

    # -----------------------------------------------------
    # Existing update tokens for non-migrated products
    # -----------------------------------------------------

    expected = os.getenv(
        f'UPDATE_TOKEN_'
        f'{product.upper().replace("-", "_")}_'
        f'{channel.upper()}'
    )

    if not expected or not hmac.compare_digest(
        supplied,
        'Bearer ' + expected
    ):
        abort(401)


# =========================================================
# CHECK FOR APPLICATION UPDATES
# =========================================================

@api.get('/products/<slug>/updates')
@limiter.limit('60 per minute')
def updates(slug):

    channel = request.args.get(
        'channel',
        'stable'
    )

    installed_version = request.args.get(
        'version',
        ''
    )

    if channel not in CHANNELS:
        abort(400)

    try:

        installed = version(installed_version)

    except ValueError:

        abort(400)

    try:

        # Verify current application authorization.
        authorize(slug, channel)

        # Retrieve published releases for this channel.
        candidates = Release.query.filter_by(
            product=slug,
            channel=channel,
            status='published'
        ).all()

        latest = max(
            candidates,
            key=lambda release: version(release.version),
            default=None
        )

        # No newer release is available.
        if not latest or version(latest.version) <= installed:

            response = jsonify(
                update_available=False,
                current_version=installed_version
            )

        else:

            response = jsonify(
                update_available=True,
                current_version=installed_version,
                latest_version=latest.version,
                manifest=manifest(latest),
                signature=latest.signature,
                release_notes=latest.notes,
                mandatory=latest.mandatory,
                channel=channel,
                download_url=url_for(
                    'api.download',
                    rid=latest.id
                )
            )

        # Release database locks acquired during
        # application authorization.
        db.session.commit()

        return response

    except Exception:

        db.session.rollback()

        raise


# =========================================================
# AUTHORIZED APPLICATION RELEASE DOWNLOAD
# =========================================================

@api.get('/releases/<int:rid>/download')
@limiter.limit('30 per minute')
def download(rid):

    try:

        release = db.session.get(Release, rid)

        if not release or release.status != 'published':
            abort(404)

        # Revalidate the application session and license.
        # A successful update check does not automatically
        # authorize a subsequent download.
        authorize(
            release.product,
            release.channel
        )

        # Refresh and lock the release before issuing
        # the download URL.
        release = Release.query.filter_by(
            id=rid
        ).populate_existing().with_for_update().first()

        if not release or release.status != 'published':
            abort(404)

        # Recheck channel authorization in case the
        # release changed while processing the request.
        authorize(
            release.product,
            release.channel
        )

        # Generate a temporary Cloudflare R2 download URL.
        download_url = storage().generate_presigned_url(
            'get_object',
            Params={
                'Bucket': bucket(),
                'Key': release.object_key
            },
            ExpiresIn=300
        )

        # Record the authorized download request.
        release.downloads += 1

        db.session.commit()

        return redirect(download_url, 302)

    except Exception:

        db.session.rollback()

        raise