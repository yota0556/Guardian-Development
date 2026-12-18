
"""Guardian Development customer checkout."""

import os
import secrets

from datetime import datetime, timezone, timedelta

from flask import (
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
    current_app
)

from management import db, limiter, Product

from accounts import (
    accounts,
    Customer,
    CustomerSession,
    digest
)

from customer_admin import account_available
from sqlalchemy import or_, case, func

from billing import (
    BillingAccount,
    BillingPrice,
    BillingCheckout,
    BillingSubscription,
    BillingSubscriptionItem,
    billing_enabled,
    stripe_client,
    now
)

from licensing import License


# =========================================================
# CONFIGURATION
# =========================================================

PUBLIC_BASE_URL = 'https://www.guardiandevelopment.net'


def configured_values(name):

    return {
        value.strip()
        for value in os.getenv(name, '').split(',')
        if value.strip()
    }


def is_internal_tester(user):

    if not user or user.company_id:
        return False

    return str(user.id) in configured_values(
        'STRIPE_TEST_CUSTOMER_IDS'
    )


def is_internal_price(price):

    return str(price.id) in configured_values(
        'STRIPE_TEST_PRICE_IDS'
    )


def stripe_datetime(value):

    if not value:
        return None

    return datetime.fromtimestamp(
        value,
        timezone.utc
    ).replace(tzinfo=None)


# =========================================================
# ACCOUNT VALIDATION
# =========================================================

def require_billing_customer(lock=False):

    if not g.customer:
        abort(401)

    query = Customer.query.filter_by(
        id=g.customer.id
    ).populate_existing()

    if lock:
        query = query.with_for_update()

    user = query.first_or_404()

    if not account_available(user):
        abort(403)

    # Personal checkout only during initial testing.
    if user.company_id:
        abort(403)

    raw = session.get('customer_session')

    if not raw:
        abort(401)

    active_session = db.session.get(
        CustomerSession,
        digest(raw)
    )

    if (
        not active_session
        or active_session.customer_id != user.id
        or active_session.expires <= now()
    ):
        abort(401)

    return user


# =========================================================
# PRICE ACCESS
# =========================================================

def can_purchase_price(user, price):

    if not account_available(user):
        return False

    if user.company_id:
        return False

    if not price.active:
        return False

    if not price.stripe_price_id:
        return False

    if price.billing_type != 'subscription':
        return False

    if price.audience not in ('personal', 'both'):
        return False

    if price.seat_based:
        return False

    if is_internal_price(price):

        return is_internal_tester(user)

    if not billing_enabled():
        return False

    if not price.visible:
        return False

    product = db.session.get(
        Product,
        price.product
    )

    return bool(product and product.visible)


def available_prices(user):

    prices = BillingPrice.query.filter_by(
        active=True
    ).order_by(
        BillingPrice.product.asc(),
        BillingPrice.amount.asc()
    ).all()

    return [
        price
        for price in prices
        if can_purchase_price(user, price)
    ]


# =========================================================
# BILLING ACCOUNT
# =========================================================

def get_billing_account(user):

    account = BillingAccount.query.filter_by(
        customer_id=user.id
    ).with_for_update().first()

    if not account:

        account = BillingAccount(
            customer_id=user.id,
            billing_email=user.email
        )

        db.session.add(account)
        db.session.flush()

    return account


def ensure_stripe_customer(account, user):

    client = stripe_client()

    if account.stripe_customer_id:

        customer = client.v1.customers.retrieve(
            account.stripe_customer_id
        )

        if getattr(customer, 'deleted', False):
            raise ValueError(
                'The Stripe billing customer was deleted.'
            )

        metadata = customer.metadata.to_dict()

        if metadata.get('guardian_customer_id') != user.id:
            raise ValueError(
                'Stripe customer ownership could not be verified.'
            )

        return customer.id

    customer = client.v1.customers.create(

        {
            'email': user.email,

            'name': user.name,

            'metadata': {
                'guardian_customer_id': user.id,
                'guardian_billing_account_id': str(account.id)
            }
        },

        options={
            'idempotency_key':
                f'guardian-customer-{user.id}'
        }

    )

    account.stripe_customer_id = customer.id

    return customer.id


# =========================================================
# DUPLICATE PURCHASE PROTECTION
# =========================================================

def has_existing_subscription(account, price):

    existing = (
        db.session.query(BillingSubscriptionItem.id)
        .join(
            BillingSubscription,
            BillingSubscription.id
            == BillingSubscriptionItem.subscription_id
        )
        .join(
            BillingPrice,
            BillingPrice.id
            == BillingSubscriptionItem.billing_price_id
        )
        .filter(
            BillingSubscription.billing_account_id
            == account.id,

            BillingPrice.product == price.product,

            BillingSubscription.status.in_(
                (
                    'active',
                    'trialing',
                    'past_due',
                    'unpaid',
                    'incomplete',
                    'paused'
                )
            )
        )
        .first()
    )

    return existing is not None


def has_existing_paid_license(user, price):

    licenses = License.query.filter_by(
        customer_id=user.id,
        product=price.product,
        source='stripe',
        revoked=False
    ).all()

    return any(
        license.expires is None
        or license.expires > now()
        for license in licenses
    )


def existing_checkout(account, price):

    return (
        BillingCheckout.query
        .join(
            BillingPrice,
            BillingPrice.id
            == BillingCheckout.billing_price_id
        )
        .filter(
            BillingCheckout.billing_account_id
            == account.id,

            BillingPrice.product == price.product,

            BillingCheckout.status.in_(
                ('pending', 'open', 'awaiting_payment')
            )
        )
        .order_by(
            BillingCheckout.created.desc()
        )
        .with_for_update(
            of=BillingCheckout
        )
        .first()
    )


# =========================================================
# STRIPE PRICE VERIFICATION
# =========================================================

def verify_stripe_price(price):

    client = stripe_client()

    remote = client.v1.prices.retrieve(
        price.stripe_price_id
    )

    metadata = remote.metadata.to_dict()

    if (
        not remote.active
        or remote.product != price.stripe_product_id
        or remote.unit_amount != price.amount
        or remote.currency != price.currency
        or remote.type != 'recurring'
        or metadata.get('guardian_price_id') != str(price.id)
    ):

        raise ValueError(
            'Stripe pricing could not be verified.'
        )

    if (
        not remote.recurring
        or remote.recurring.interval != price.interval
        or remote.recurring.interval_count != price.interval_count
    ):

        raise ValueError(
            'Stripe subscription interval does not match.'
        )


# =========================================================
# CUSTOMER BILLING PAGE
# =========================================================

BILLING_PAGE_SIZE = 10

ONGOING_SUBSCRIPTION_STATUSES = (
    'active',
    'trialing',
    'past_due',
    'unpaid',
    'incomplete',
    'paused'
)

BILLING_STATUS_FILTERS = (
    'ongoing',
    'all',
    'active',
    'past_due',
    'canceled',
    'unpaid',
    'paused',
    'incomplete',
    'incomplete_expired',
    'trialing'
)


def billing_search_pattern(value):

    value = (
        value.replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )

    return f'%{value}%'


def billing_product_name(product):

    if not product:
        return None

    return (
        product.data.get('name')
        or product.data.get('title')
        or product.slug
    )


def customer_subscription_query(account):

    query = (
        db.session.query(
            BillingSubscription,
            BillingSubscriptionItem,
            BillingPrice,
            Product,
            License
        )
        .select_from(BillingSubscription)
        .join(
            BillingSubscriptionItem,
            BillingSubscriptionItem.subscription_id
            == BillingSubscription.id
        )
        .join(
            BillingPrice,
            BillingPrice.id
            == BillingSubscriptionItem.billing_price_id
        )
        .outerjoin(
            Product,
            Product.slug == BillingPrice.product
        )
        .outerjoin(
            License,
            License.id
            == BillingSubscriptionItem.license_id
        )
    )

    if not account:

        return query.filter(
            BillingSubscription.id == -1
        )

    return query.filter(
        BillingSubscription.billing_account_id
        == account.id
    )


def filter_customer_subscriptions(
    query,
    search='',
    status='ongoing'
):

    if status == 'ongoing':

        query = query.filter(
            BillingSubscription.status.in_(
                ONGOING_SUBSCRIPTION_STATUSES
            )
        )

    elif status != 'all':

        query = query.filter(
            BillingSubscription.status == status
        )

    if search:

        pattern = billing_search_pattern(search)

        query = query.filter(

            or_(

                BillingPrice.name.ilike(
                    pattern,
                    escape='\\'
                ),

                BillingPrice.product.ilike(
                    pattern,
                    escape='\\'
                ),

                Product.data['name'].as_string().ilike(
                    pattern,
                    escape='\\'
                ),

                Product.data['title'].as_string().ilike(
                    pattern,
                    escape='\\'
                )

            )

        )

    return query


def customer_subscription_statistics(account):

    if not account:

        return {
            'active': 0,
            'canceled': 0,
            'attention': 0
        }

    counts = dict(

        db.session.query(

            BillingSubscription.status,

            func.count(BillingSubscription.id)

        ).filter(

            BillingSubscription.billing_account_id
            == account.id

        ).group_by(

            BillingSubscription.status

        ).all()

    )

    return {

        'active': (
            counts.get('active', 0)
            + counts.get('trialing', 0)
        ),

        'canceled': counts.get('canceled', 0),

        'attention': (
            counts.get('past_due', 0)
            + counts.get('unpaid', 0)
            + counts.get('incomplete', 0)
            + counts.get('paused', 0)
        )

    }


def billing_pagination(total, requested_page):

    pages = max(
        1,
        (total + BILLING_PAGE_SIZE - 1)
        // BILLING_PAGE_SIZE
    )

    page = min(
        max(requested_page, 1),
        pages
    )

    offset = (
        page - 1
    ) * BILLING_PAGE_SIZE

    return {

        'page': page,

        'pages': pages,

        'total': total,

        'offset': offset,

        'first': offset + 1 if total else 0,

        'last': min(
            offset + BILLING_PAGE_SIZE,
            total
        ),

        'has_prev': page > 1,

        'has_next': page < pages,

        'prev_num': page - 1,

        'next_num': page + 1

    }


def customer_available_plans(user, account):

    prices = []

    for price in available_prices(user):

        if account and has_existing_subscription(
            account,
            price
        ):
            continue

        if has_existing_paid_license(
            user,
            price
        ):
            continue

        prices.append(price)

    return prices


def filter_available_plans(
    prices,
    products,
    search
):

    if not search:
        return prices

    search = search.casefold()

    return [

        price

        for price in prices

        if search in price.name.casefold()

        or search in price.product.casefold()

        or search in products.get(
            price.product,
            price.product
        ).casefold()

    ]


@accounts.get('/billing')
@limiter.limit('60 per minute')
def billing_store():

    if not g.customer:

        return redirect(
            url_for('accounts.signin')
        )

    user = require_billing_customer()

    account = BillingAccount.query.filter_by(
        customer_id=user.id
    ).first()

    # Independent search and pagination parameters.

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    status = request.args.get(
        'status', 'ongoing'
    )

    if status not in BILLING_STATUS_FILTERS:
        status = 'ongoing'

    requested_page = request.args.get(
        'page', 1, type=int
    )

    plan_search = request.args.get(
        'plan_q', ''
    ).strip()[:150]

    requested_plan_page = request.args.get(
        'plan_page', 1, type=int
    )

    # Product display names.

    products = {

        product.slug: billing_product_name(product)

        for product in Product.query.all()

    }

    # Customer subscriptions.

    query = filter_customer_subscriptions(

        customer_subscription_query(account),

        search=search,

        status=status

    )

    subscription_total = query.count()

    pagination = billing_pagination(

        subscription_total,

        requested_page

    )

    records = query.order_by(

        case(

            (
                BillingSubscription.status.in_(
                    ONGOING_SUBSCRIPTION_STATUSES
                ),
                0
            ),

            else_=1

        ),

        BillingSubscription.created.desc(),

        BillingSubscriptionItem.id.desc()

    ).offset(

        pagination['offset']

    ).limit(

        BILLING_PAGE_SIZE

    ).all()

    subscriptions = []

    for subscription, item, price, product, license in records:

        subscriptions.append({

            'subscription': subscription,

            'item': item,

            'price': price,

            'license': license,

            'product_name': (
                billing_product_name(product)
                or price.product
            )

        })

    # Available pricing plans.

    prices = customer_available_plans(
        user,
        account
    )

    prices = filter_available_plans(

        prices,

        products,

        plan_search

    )

    plan_pagination = billing_pagination(

        len(prices),

        requested_plan_page

    )

    prices = prices[

        plan_pagination['offset']:

        plan_pagination['offset']
        + BILLING_PAGE_SIZE

    ]

    return render_template(

        'customer_billing.html',

        prices=prices,

        products=products,

        subscriptions=subscriptions,

        billing_account=account,

        can_manage_billing=bool(
            account and account.stripe_customer_id
        ),

        internal_tester=is_internal_tester(user),

        public_checkout=billing_enabled(),

        internal_prices=configured_values(
            'STRIPE_TEST_PRICE_IDS'
        ),

        billing_stats=customer_subscription_statistics(
            account
        ),

        search=search,

        status=status,

        pagination=pagination,

        plan_search=plan_search,

        plan_pagination=plan_pagination

    )


# =========================================================
# BILLING SEARCH AUTOCOMPLETE
# =========================================================

@accounts.get('/billing/suggestions')
@limiter.limit('120 per minute')
def billing_suggestions():

    from flask import jsonify

    user = require_billing_customer()

    search = request.args.get(
        'q', ''
    ).strip()[:150]

    search_type = request.args.get(
        'type', 'subscriptions'
    )

    status = request.args.get(
        'status', 'ongoing'
    )

    if status not in BILLING_STATUS_FILTERS:
        status = 'ongoing'

    if len(search) < 2:

        return jsonify({
            'suggestions': []
        })

    account = BillingAccount.query.filter_by(
        customer_id=user.id
    ).first()

    suggestions = []

    seen = set()

    def add_suggestion(name, detail):

        key = name.casefold()

        if key in seen:
            return

        if len(suggestions) >= 8:
            return

        seen.add(key)

        suggestions.append({

            'value': name,

            'label': name,

            'detail': detail

        })

    if search_type == 'subscriptions':

        query = filter_customer_subscriptions(

            customer_subscription_query(account),

            search=search,

            status=status

        )

        records = query.order_by(

            BillingSubscription.created.desc(),

            BillingSubscriptionItem.id.desc()

        ).limit(50).all()

        for subscription, item, price, product, license in records:

            product_name = (
                billing_product_name(product)
                or price.product
            )

            add_suggestion(
                product_name,
                'Software product'
            )

            add_suggestion(
                price.name,
                product_name
            )

            if len(suggestions) >= 8:
                break

    elif search_type == 'plans':

        products = {

            product.slug: billing_product_name(product)

            for product in Product.query.all()

        }

        prices = customer_available_plans(
            user,
            account
        )

        prices = filter_available_plans(

            prices,

            products,

            search

        )

        for price in prices:

            product_name = products.get(
                price.product,
                price.product
            )

            add_suggestion(
                product_name,
                'Software product'
            )

            add_suggestion(
                price.name,
                product_name
            )

            if len(suggestions) >= 8:
                break

    else:

        abort(400)

    return jsonify({
        'suggestions': suggestions
    })


# =========================================================
# CREATE CHECKOUT SESSION
# =========================================================

@accounts.post('/billing/checkout/<int:price_id>')
@limiter.limit('10 per minute')
def billing_start_checkout(price_id):

    user = require_billing_customer(lock=True)

    price = BillingPrice.query.filter_by(
        id=price_id
    ).populate_existing().with_for_update().first_or_404()

    if not can_purchase_price(user, price):
        abort(403)

    from logistics_signup import checkout_context, checkout_return, mark_checkout
    signup_product = price.product if price.product in ("enroute", "tsp") else "enroute"
    app_signup = checkout_context(user, price, signup_product)

    try:

        # Until verified webhook processing is installed,
        # do not accept payments.
        if not current_app.config.get(
            'GUARDIAN_PAYMENT_PROCESSING_READY',
            False
        ):

            raise ValueError(
                'Checkout is not ready to accept payments yet.'
            )

        account = get_billing_account(user)

        if has_existing_subscription(account, price):

            raise ValueError(
                'You already have a subscription for this product.'
            )

        if has_existing_paid_license(user, price):

            raise ValueError(
                'You already have a paid license for this product.'
            )

        client = stripe_client()

        previous = existing_checkout(account, price)

        if previous:

            if not previous.stripe_session_id:

                raise ValueError(
                    'A previous checkout is awaiting reconciliation. '
                    'Please contact support.'
                )

            remote = client.v1.checkout.sessions.retrieve(
                previous.stripe_session_id
            )

            if remote.status == 'open':

                if previous.billing_price_id != price.id:

                    raise ValueError(
                        'You already have an open checkout '
                        'for another pricing plan.'
                    )

                if not remote.url:

                    raise ValueError(
                        'The existing checkout is unavailable.'
                    )

                if app_signup:
                    mark_checkout(signup_product, user, previous)
                db.session.commit()

                return redirect(remote.url, code=303)

            if remote.status == 'complete':

                previous.status = 'awaiting_payment'

                db.session.commit()

                flash(
                    'Your previous checkout is awaiting confirmation.'
                )

                if app_signup:
                    return redirect(url_for('accounts.billing_success', session_id=previous.stripe_session_id, app_signup=signup_product), 303)
                return redirect(
                    url_for('accounts.billing_store')
                )

            if remote.status == 'expired':

                previous.status = 'expired'

            else:

                raise ValueError(
                    'The previous checkout could not be verified.'
                )

        verify_stripe_price(price)

        stripe_customer_id = ensure_stripe_customer(
            account,
            user
        )

        checkout = BillingCheckout(

            billing_account_id=account.id,

            billing_price_id=price.id,

            initiated_by=user.id,

            quantity=1,

            status='pending',

            idempotency_key=(
                'guardian-checkout-'
                + secrets.token_hex(24)
            )

        )

        db.session.add(checkout)
        db.session.flush()

        if app_signup:
            mark_checkout(signup_product, user, checkout)

        checkout_id = checkout.id
        checkout_key = checkout.idempotency_key

        metadata = {

            'guardian_checkout_id': str(checkout.id),

            'guardian_customer_id': user.id,

            'guardian_billing_account_id': str(account.id),

            'guardian_price_id': str(price.id),

            'guardian_product': price.product

        }

        params = {

            'mode': 'subscription',

            'customer': stripe_customer_id,

            'client_reference_id': str(checkout.id),

            'line_items': [
                {
                    'price': price.stripe_price_id,
                    'quantity': 1
                }
            ],

            'metadata': metadata,

            'subscription_data': {
                'metadata': metadata
            },

            'success_url': (
                PUBLIC_BASE_URL
                + url_for('accounts.billing_success')
                + '?session_id={CHECKOUT_SESSION_ID}'
                + ("&app_signup=" + signup_product if app_signup else "")
            ),

            'cancel_url': (
                PUBLIC_BASE_URL
                + (checkout_return(signup_product) if app_signup else url_for('accounts.billing_cancel'))
            ),

            'allow_promotion_codes': True,

            'expires_at': int(
                (
                    datetime.now(timezone.utc)
                    + timedelta(minutes=45)
                ).timestamp()
            )

        }

        # Persist the checkout before contacting Stripe.
        # A failed network response must not lose our record.
        db.session.commit()

        remote = client.v1.checkout.sessions.create(

            params,

            options={
                'idempotency_key': checkout_key
            }

        )

        checkout = BillingCheckout.query.filter_by(
            id=checkout_id
        ).with_for_update().first_or_404()

        checkout.stripe_session_id = remote.id

        checkout.expires = stripe_datetime(
            remote.expires_at
        )

        if checkout.status == 'pending':
            checkout.status = 'open'

        db.session.commit()

        if not remote.url:

            raise ValueError(
                'Stripe did not return a checkout URL.'
            )

        return redirect(remote.url, code=303)

    except ValueError as exc:

        db.session.rollback()

        flash(str(exc))

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Guardian checkout creation failed.'
        )

        flash(
            'Checkout could not be started. '
            'Please contact support if the issue continues.'
        )

    if app_signup:
        return redirect(checkout_return(signup_product), 303)

    return redirect(
        url_for('accounts.billing_store')
    )


# =========================================================
# CHECKOUT RETURN
# =========================================================

@accounts.get('/billing/success')
@limiter.limit('30 per minute')
def billing_success():

    if not g.customer:

        return redirect(
            url_for('accounts.signin')
        )

    user = require_billing_customer()

    stripe_session_id = request.args.get(
        'session_id', ''
    ).strip()

    if not stripe_session_id:
        abort(400)

    checkout = (
        BillingCheckout.query
        .join(
            BillingAccount,
            BillingAccount.id
            == BillingCheckout.billing_account_id
        )
        .filter(
            BillingCheckout.stripe_session_id
            == stripe_session_id,

            BillingAccount.customer_id == user.id
        )
        .first_or_404()
    )

    from logistics_signup import success_response
    price = db.session.get(BillingPrice, checkout.billing_price_id)
    app_response = success_response(user, checkout, price)
    if app_response is not None:
        return app_response

    return render_template(

        'customer_billing_success.html',

        checkout=checkout

    )


# =========================================================
# CANCELLED CHECKOUT
# =========================================================

@accounts.get('/billing/cancel')
def billing_cancel():

    if not g.customer:

        return redirect(
            url_for('accounts.signin')
        )

    flash(
        'You returned from checkout. '
        'You can resume your existing checkout from this page.'
    )

    return redirect(
        url_for('accounts.billing_store')
    )

# =========================================================
# STRIPE CUSTOMER PORTAL
# =========================================================

@accounts.post('/billing/portal')
@limiter.limit('10 per minute')
def billing_portal():

    user = require_billing_customer(lock=True)

    account = BillingAccount.query.filter_by(
        customer_id=user.id
    ).with_for_update().first()

    if not account or not account.stripe_customer_id:

        flash(
            'No billing account is currently available.'
        )

        return redirect(
            url_for('accounts.billing_store')
        )

    try:

        client = stripe_client()

        customer = client.v1.customers.retrieve(
            account.stripe_customer_id
        )

        if getattr(customer, 'deleted', False):

            raise ValueError(
                'Stripe billing account no longer exists.'
            )

        metadata = customer.metadata.to_dict()

        if metadata.get('guardian_customer_id') != user.id:

            raise ValueError(
                'Billing account ownership could not be verified.'
            )

        portal = client.v1.billing_portal.sessions.create(
            {
                'customer': account.stripe_customer_id,

                'return_url': (
                    PUBLIC_BASE_URL
                    + url_for('accounts.billing_store')
                )
            }
        )

        db.session.commit()

        return redirect(portal.url, code=303)

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Stripe customer portal creation failed.'
        )

        flash(
            'Billing management is temporarily unavailable. '
            'Please try again shortly.'
        )

        return redirect(
            url_for('accounts.billing_store')
        )