import product_media
from flask import Flask, render_template, abort, redirect, url_for, make_response
from dotenv import load_dotenv
from pathlib import Path
from datetime import date
import os

from management import (
    init,
    catalog,
    db,
    Release,
    limiter,
    latest_stable_release,
    public_download_url
)

import licensing

from accounts import accounts

import customer_admin
import billing
import billing_admin
import billing_checkout
import billing_webhooks
import billing_monitor
import customer_software
import company_billing
import company_seats
import billing_monitor
import billing_promotions
import application_licensing
import application_auth
import enroute_sso
import logistics_signup
import application_access
import tsp_billing_handoff
import application_admin
import application_customer
import application_security
import legal
import legal_admin

from legal import (
    LegalDocument,
    DOCUMENT_TYPES,
    current_document,
    now
)

from seat_reconciliation import (
    register_seat_reconciliation_commands
)

load_dotenv(Path(__file__).with_name('.env'))

app = Flask(__name__)

# Personal payment processing
app.config['GUARDIAN_PAYMENT_PROCESSING_READY'] = (
    os.getenv(
        'GUARDIAN_PAYMENT_PROCESSING_READY',
        'false'
    ).strip().lower() in ('true', '1', 'yes')
)

# Company payment processing
app.config['GUARDIAN_COMPANY_PAYMENT_PROCESSING_READY'] = (
    os.getenv(
        'GUARDIAN_COMPANY_PAYMENT_PROCESSING_READY',
        'false'
    ).strip().lower() in ('true', '1', 'yes')
)

init(app)
register_seat_reconciliation_commands(app)

app.register_blueprint(accounts)


@app.context_processor
def globals_for_templates():
    return dict(current_year=date.today().year, support_email=os.getenv('SUPPORT_EMAIL', 'support@guardiandevelopment.net'))

@app.route('/')
@app.route('/home')
def home():
    return render_template('home.html', products=catalog())

@app.route('/products')
def products():
    return render_template('products.html', products=catalog())

@app.route('/products/<slug>')
def product(slug):

    PRODUCTS = catalog()

    if slug not in PRODUCTS:
        abort(404)

    if slug == 'tsp':

        return render_template(
            'tsp.html',
            product=PRODUCTS[slug],
            release=latest_stable_release(slug)
        )

    if slug == 'texture-workshop':

        return render_template(
            'texture_workshop.html',
            product=PRODUCTS[slug],
            release=latest_stable_release(slug)
        )

    return render_template(
        'product.html',
        product=PRODUCTS[slug]
    )

@app.get('/downloads/texture-workshop')
@limiter.limit('10 per minute')
def texture_workshop_download():

    slug = 'texture-workshop'

    products = catalog()

    if slug not in products:
        abort(404)

    if products[slug].get('access') != 'free':
        abort(403)

    release = latest_stable_release(slug)

    if not release:
        abort(404)

    download_url = public_download_url(release)

    Release.query.filter_by(id=release.id).update({
        Release.downloads: Release.downloads + 1
    })

    db.session.commit()

    response = redirect(download_url, code=302)

    response.headers['Cache-Control'] = 'no-store'

    return response

@app.get('/docs/tsp')
def tsp_docs():
    if 'tsp' not in catalog():
        abort(404)

    return render_template('tsp_docs.html')


@app.get('/downloads/tsp')
@limiter.limit('10 per minute')
def tsp_download():

    if 'tsp' not in catalog():
        abort(404)

    release = latest_stable_release('tsp')

    if not release:
        abort(404)

    download_url = public_download_url(release)

    # Increment download counter
    Release.query.filter_by(id=release.id).update({
        Release.downloads: Release.downloads + 1
    })

    db.session.commit()

    # Redirect browser to Cloudflare R2
    response = redirect(download_url, code=302)
    response.headers['Cache-Control'] = 'no-store'

    return response

@app.route('/about')
def about():
    return render_template('about.html')

@app.route('/support')
def support():
    return render_template('support.html', products=catalog())

@app.route('/docs')
def docs():
    return render_template('docs.html', products=catalog())

@app.route('/contact')
def contact():
    return render_template('contact.html', google_form_url=os.getenv('YOUR_GOOGLE_FORM_URL'))

# =========================================================
# Public Legal Documents
# =========================================================

LEGAL_PUBLIC_ROUTES = {
    'terms': {
        'endpoint': 'terms_of_service',
        'fallback': 'terms_of_service.html'
    },
    'privacy': {
        'endpoint': 'privacy_policy',
        'fallback': 'privacy_policy.html'
    },
    'cancellation': {
        'endpoint': 'cancel_policy',
        'fallback': 'cancel_policy.html'
    }
}


def legal_public_response(template, **context):

    response = make_response(
        render_template(template, **context)
    )

    # Prevent cached documents from remaining visible
    # after a new version becomes effective.

    response.headers['Cache-Control'] = 'no-store'

    return response


def render_legal_document(document_type, version=None):

    if document_type not in LEGAL_PUBLIC_ROUTES:
        abort(404)

    timestamp = now()

    configuration = LEGAL_PUBLIC_ROUTES[document_type]

    active_document = current_document(
        document_type,
        at=timestamp
    )

    if version is not None:

        document = (
            LegalDocument.query
            .filter(
                LegalDocument.document_type == document_type,
                LegalDocument.version == version,
                LegalDocument.status.in_(
                    ('published', 'superseded')
                ),
                LegalDocument.effective_at <= timestamp
            )
            .first_or_404()
        )

    else:

        document = active_document

    # Preserve the existing public policy until
    # the first database version becomes effective.

    if document is None:

        return legal_public_response(
            configuration['fallback']
        )

    # Do not display content that fails verification.

    if not document.verify_content():

        app.logger.error(
            'Legal document integrity check failed: %s',
            document.id
        )

        abort(503)

    historical_versions = (
        LegalDocument.query
        .filter(
            LegalDocument.document_type == document_type,
            LegalDocument.status.in_(
                ('published', 'superseded')
            ),
            LegalDocument.effective_at <= timestamp
        )
        .order_by(
            LegalDocument.effective_at.desc(),
            LegalDocument.id.desc()
        )
        .all()
    )

    is_current = (
        active_document is not None
        and active_document.id == document.id
    )

    return legal_public_response(
        'legal_document.html',
        document=document,
        document_type=document_type,
        document_types=DOCUMENT_TYPES,
        legal_routes=LEGAL_PUBLIC_ROUTES,
        active_document=active_document,
        historical_versions=historical_versions,
        is_current=is_current,
        current_endpoint=configuration['endpoint']
    )


@app.get('/privacy-policy')
def privacy_policy():

    return render_legal_document('privacy')


@app.get('/terms-of-service')
def terms_of_service():

    return render_legal_document('terms')


@app.get('/cancel-policy')
def cancel_policy():

    return render_legal_document('cancellation')


@app.get('/legal/<document_type>/<version>')
def legal_document_version(document_type, version):

    return render_legal_document(
        document_type,
        version=version
    )

@app.get('/docs/subscriptions')
def subscription_guide():
    return render_template('subscription_guide.html')

@app.route('/bots')
@app.route('/ark-guardian')
@app.route('/ark-pop')
@app.route('/guardian')
@app.route('/tickets')
@app.route('/docs/ark-guardian')
@app.route('/docs/ark-pop')
@app.route('/docs/guardian')
@app.route('/docs/tickets')
def legacy():
    return redirect(url_for('support'), code=302)

@app.errorhandler(404)
def not_found(error):
    return render_template('error.html', code=404, message='This page could not be found.'), 404

@app.errorhandler(500)
def server_error(error):
    return render_template('error.html', code=500, message='Something went wrong. Please try again later.'), 500

@app.cli.command("migrate-license-audit")
def migrate_license_audit_command():

    licensing.migrate_license_audit()

    print("License audit migration complete.")

@app.cli.command("migrate-application-sessions")
def migrate_application_sessions_command():
    """Replace the single-device index without deleting existing sessions."""
    from application_session_policy import migrate_session_index
    migrate_session_index(db.engine)
    print('Application session migration complete.')


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', '8080')))
