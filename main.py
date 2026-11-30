from flask import Flask, render_template, abort, redirect, url_for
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
import application_access
import application_admin
import application_customer
import application_security
import legal
import legal_admin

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

@app.route('/privacy-policy')
def privacy_policy():
    return render_template('privacy_policy.html')

@app.route('/terms-of-service')
def terms_of_service():
    return render_template('terms_of_service.html')

@app.route('/cancel-policy')
def cancel_policy():
    return render_template('cancel_policy.html')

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

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', '8080')))
