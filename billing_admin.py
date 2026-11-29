import os
import secrets

from decimal import Decimal, InvalidOperation

from flask import (
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
    current_app
)

from flask_login import login_required

from management import (
    db,
    admin,
    limiter,
    Product,
    audit
)

from billing import (
    BillingPrice,
    billing_enabled,
    stripe_client
)


# =========================================================
# STRIPE CONFIGURATION
# =========================================================

def stripe_mode():

    key = os.getenv(
        'STRIPE_SECRET_KEY', ''
    ).strip()

    if key.startswith(('sk_test_', 'rk_test_')):
        return 'test'

    if key.startswith(('sk_live_', 'rk_live_')):
        return 'live'

    return 'unconfigured'


def require_stripe_configuration():

    mode = stripe_mode()

    if mode not in ('test', 'live'):

        raise ValueError(
            'Stripe is not configured. '
            'Check your STRIPE_SECRET_KEY environment variable.'
        )

    return mode


def product_name(product):

    return (
        product.data.get('name')
        or product.data.get('title')
        or product.slug
    )


def billing_audit(action, price):

    audit(
        f'Billing: {action} | '
        f'Price #{price.id} | '
        f'Product: {price.product}'
    )


# =========================================================
# PRICE VALIDATION
# =========================================================

def parse_price_form():

    slug = request.form.get(
        'product', ''
    ).strip()

    product = db.session.get(Product, slug)

    if not product:
        raise ValueError('Invalid product.')

    name = request.form.get(
        'name', ''
    ).strip()

    if not name or len(name) > 150:
        raise ValueError('Enter a valid plan name.')

    billing_type = request.form.get(
        'billing_type', ''
    )

    if billing_type not in (
        'free',
        'subscription',
        'one_time'
    ):
        raise ValueError('Invalid billing type.')

    audience = request.form.get(
        'audience', 'both'
    )

    if audience not in (
        'personal',
        'company',
        'both'
    ):
        raise ValueError('Invalid audience.')

    currency = request.form.get(
        'currency', 'usd'
    ).lower()

    # USD only during initial development.
    if currency != 'usd':
        raise ValueError('Only USD is supported.')

    try:

        amount = Decimal(
            request.form.get('amount', '0')
        )

        if not amount.is_finite():
            raise ValueError('Invalid price.')

        if amount < 0 or amount > 999999.99:
            raise ValueError('Price is out of range.')

        if amount != amount.quantize(
            Decimal('0.01')
        ):
            raise ValueError(
                'Use no more than two decimal places.'
            )

        cents = int(amount * 100)

    except (InvalidOperation, OverflowError):

        raise ValueError('Invalid price amount.')

    if billing_type == 'free':

        cents = 0

    elif cents < 50:

        raise ValueError(
            'Paid plans must cost at least $0.50.'
        )

    interval = None
    interval_count = 1

    if billing_type == 'subscription':

        interval = request.form.get(
            'interval', 'month'
        )

        if interval not in ('month', 'year'):

            raise ValueError(
                'Invalid subscription interval.'
            )

    seat_based = (
        request.form.get('seat_based') == '1'
    )

    minimum_seats = 1
    maximum_seats = 1

    if seat_based:

        if audience != 'company':

            raise ValueError(
                'Seat-based plans must be company-only.'
            )

        try:

            minimum_seats = int(
                request.form.get('minimum_seats', '1')
            )

            maximum_seats = int(
                request.form.get('maximum_seats', '100')
            )

        except ValueError:

            raise ValueError('Invalid seat limits.')

        if not (
            1 <= minimum_seats <= maximum_seats <= 1000
        ):

            raise ValueError(
                'Seat limits must be between 1 and 1000.'
            )

    return {

        'product': product.slug,
        'name': name,
        'amount': cents,
        'currency': currency,
        'billing_type': billing_type,
        'interval': interval,
        'interval_count': interval_count,
        'audience': audience,
        'seat_based': seat_based,
        'minimum_seats': minimum_seats,
        'maximum_seats': maximum_seats

    }


# =========================================================
# STRIPE PRODUCT AND PRICE CREATION
# =========================================================

def publish_price(price):

    require_stripe_configuration()

    if price.active:
        raise ValueError('This plan is already published.')

    # Free plans do not need Stripe.
    if price.billing_type == 'free':

        price.active = True
        price.visible = True

        return

    product = db.session.get(
        Product, price.product
    )

    if not product:
        raise ValueError('Product no longer exists.')

    client = stripe_client()

    # Stable Stripe product ID.
    stripe_product_id = f'guardian_{product.slug}'

    try:

        stripe_product = client.v1.products.retrieve(
            stripe_product_id
        )

    except Exception as exc:

        # Only create when Stripe confirms the
        # product does not exist.
        if getattr(exc, 'code', None) != 'resource_missing':
            raise

        stripe_product = client.v1.products.create(

            {
                'id': stripe_product_id,

                'name': product_name(product),

                'metadata': {
                    'guardian_product': product.slug
                }
            },

            options={
                'idempotency_key':
                    f'guardian-product-{product.slug}'
            }

        )

    # Convert Stripe metadata into a Python dictionary.
    product_metadata = stripe_product.metadata.to_dict()

    if (
        product_metadata.get('guardian_product')
        != product.slug
    ):

        raise ValueError(
            'Stripe product ownership could not be verified.'
        )

    if not stripe_product.active:

        raise ValueError(
            'The Stripe product is archived.'
        )

    price.stripe_product_id = stripe_product.id

    # A previously published plan can be reactivated
    # without creating another Stripe price.
    if price.stripe_price_id:

        existing = client.v1.prices.retrieve(
            price.stripe_price_id
        )

        # Convert Stripe metadata into a Python dictionary.
        price_metadata = existing.metadata.to_dict()

        if (
            existing.product != stripe_product.id
            or existing.unit_amount != price.amount
            or existing.currency != price.currency
            or price_metadata.get('guardian_price_id')
                != str(price.id)
        ):

            raise ValueError(
                'Existing Stripe price does not match '
                'the Guardian pricing plan.'
            )

        client.v1.prices.update(

            price.stripe_price_id,

            {'active': True}

        )

    else:

        params = {

            'product': stripe_product.id,

            'unit_amount': price.amount,

            'currency': price.currency,

            'nickname': price.name,

            'metadata': {

                'guardian_price_id': str(price.id),

                'guardian_product': price.product,

                'audience': price.audience,

                'seat_based': str(
                    price.seat_based
                ).lower()

            }

        }

        if price.billing_type == 'subscription':

            params['recurring'] = {

                'interval': price.interval,

                'interval_count': price.interval_count

            }

        stripe_price = client.v1.prices.create(

            params,

            options={

                'idempotency_key':
                    f'guardian-price-{price.id}'

            }

        )

        price.stripe_price_id = stripe_price.id

    price.active = True
    price.visible = True


# =========================================================
# RETIRE PRICING PLAN
# =========================================================

def retire_price(price):

    require_stripe_configuration()

    if not price.active:
        raise ValueError('This plan is not active.')

    if price.stripe_price_id:

        client = stripe_client()

        client.v1.prices.update(

            price.stripe_price_id,

            {'active': False}

        )

    price.active = False
    price.visible = False


# =========================================================
# PRICING DASHBOARD
# =========================================================

@admin.get('/billing')
@login_required
def billing_dashboard():

    prices = BillingPrice.query.order_by(

        BillingPrice.product.asc(),

        BillingPrice.created.desc()

    ).all()

    products = {

        product.slug: product_name(product)

        for product in Product.query.all()

    }

    stats = {

        'total': len(prices),

        'active': sum(
            1 for price in prices if price.active
        ),

        'subscriptions': sum(

            1 for price in prices

            if price.active
            and price.billing_type == 'subscription'

        ),

        'drafts': sum(

            1 for price in prices

            if not price.active
            and not price.stripe_price_id
            and price.billing_type != 'free'

        )

    }

    return render_template(

        'admin_billing.html',

        prices=prices,

        products=products,

        stats=stats,

        stripe_mode=stripe_mode(),

        billing_enabled=billing_enabled()

    )


# =========================================================
# TEST STRIPE CONNECTION
# =========================================================

@admin.post('/billing/test-connection')
@login_required
@limiter.limit('10 per minute')
def billing_test_connection():

    try:

        mode = require_stripe_configuration()

        client = stripe_client()

        client.v1.products.list(
            {'limit': 1}
        )

        flash(
            f'Stripe connection successful. '
            f'Operating in {mode.upper()} mode.',
            'success'
        )

    except Exception:

        current_app.logger.exception(
            'Stripe connection test failed.'
        )

        flash(
            'Stripe connection failed. '
            'Check the API key and Railway logs.',
            'error'
        )

    return redirect(
        url_for('admin.billing_dashboard')
    )


# =========================================================
# CREATE PRICING PLAN
# =========================================================

@admin.route(
    '/billing/prices/new',
    methods=['GET', 'POST']
)
@login_required
@limiter.limit('30 per minute', methods=['POST'])
def billing_new_price():

    products = Product.query.order_by(
        Product.slug.asc()
    ).all()

    if request.method == 'POST':

        try:

            values = parse_price_form()

            price = BillingPrice(

                **values,

                active=False,

                visible=False

            )

            db.session.add(price)
            db.session.flush()

            billing_audit('Created draft', price)

            db.session.commit()

            flash(
                'Pricing plan created as a draft.',
                'success'
            )

            return redirect(

                url_for(
                    'admin.billing_price_detail',
                    price_id=price.id
                )

            )

        except ValueError as exc:

            db.session.rollback()

            flash(str(exc), 'error')

        except Exception:

            db.session.rollback()

            current_app.logger.exception(
                'Unable to create pricing plan.'
            )

            flash(
                'Unable to create pricing plan.',
                'error'
            )

    return render_template(

        'admin_billing_new_price.html',

        products=products,

        product_name=product_name

    )


# =========================================================
# PRICE DETAILS
# =========================================================

@admin.get('/billing/prices/<int:price_id>')
@login_required
def billing_price_detail(price_id):

    price = db.get_or_404(
        BillingPrice, price_id
    )

    product = db.session.get(
        Product, price.product
    )

    return render_template(

        'admin_billing_price_detail.html',

        price=price,

        product=product,

        product_name=product_name,

        stripe_mode=stripe_mode()

    )


# =========================================================
# PRICE ACTIONS
# =========================================================

@admin.post('/billing/prices/<int:price_id>/action')
@login_required
@limiter.limit('20 per minute')
def billing_price_action(price_id):

    price = BillingPrice.query.filter_by(

        id=price_id

    ).with_for_update().first_or_404()

    action = request.form.get('action', '')

    try:

        if action == 'publish':

            publish_price(price)

            billing_audit('Published', price)

            message = 'Pricing plan published.'

        elif action == 'retire':

            retire_price(price)

            billing_audit('Retired', price)

            message = 'Pricing plan retired.'

        elif action == 'hide':

            price.visible = False

            billing_audit('Hidden', price)

            message = 'Pricing plan hidden.'

        elif action == 'show':

            if not price.active:

                raise ValueError(
                    'Publish this plan before showing it.'
                )

            price.visible = True

            billing_audit('Made visible', price)

            message = 'Pricing plan made visible.'

        else:

            abort(400)

        db.session.commit()

        flash(message, 'success')

    except ValueError as exc:

        db.session.rollback()

        flash(str(exc), 'error')

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Stripe pricing action failed.'
        )

        flash(

            'Pricing action failed. '
            'Check the Railway logs before retrying.',

            'error'

        )

    return redirect(

        url_for(
            'admin.billing_price_detail',
            price_id=price_id
        )

    )