
"""Guardian Development company billing."""

import os
import secrets

from datetime import datetime, timezone, timedelta

from flask import (
    abort,
    g,
    session,
    flash,
    redirect,
    request,
    url_for,
    current_app,
    render_template
)

from management import (
    db,
    Product,
    limiter
)

from accounts import (
    accounts,
    Company,
    Customer,
    CustomerSession,
    digest
)

from customer_admin import account_available

from licensing import License

from billing import (
    BillingAccount,
    BillingPrice,
    BillingCheckout,
    billing_enabled,
    stripe_client,
    now
)

from billing_checkout import (
    PUBLIC_BASE_URL,
    stripe_datetime,
    has_existing_subscription,
    existing_checkout,
    verify_stripe_price
)

from sqlalchemy import or_, func, case

from billing import (
    BillingSubscription,
    BillingSubscriptionItem
)

from licensing import Assignment

from billing_checkout import (
    billing_pagination,
    billing_search_pattern,
    billing_product_name
)


# =========================================================
# CONFIGURATION
# =========================================================

COMPANY_BILLING_ROLES = (
    'owner',
    'admin'
)


def configured_values(name):

    return {
        value.strip()
        for value in os.getenv(name, '').split(',')
        if value.strip()
    }


def is_internal_company(company):

    if not company:
        return False

    return str(company.id) in configured_values(
        'STRIPE_TEST_COMPANY_IDS'
    )


def is_internal_price(price):

    return str(price.id) in configured_values(
        'STRIPE_TEST_PRICE_IDS'
    )


# =========================================================
# COMPANY BILLING AUTHORIZATION
# =========================================================

def can_manage_company_billing(user):

    return bool(
        user
        and user.company_id
        and user.role in COMPANY_BILLING_ROLES
        and account_available(user)
    )


def require_company_billing(lock=False):

    if not g.customer:
        abort(401)

    company_id = g.customer.company_id

    if not company_id:
        abort(403)

    company_query = Company.query.filter_by(
        id=company_id
    ).populate_existing()

    if lock:
        company_query = company_query.with_for_update()

    company = company_query.first()

    if not company:
        abort(403)

    user_query = Customer.query.filter_by(
        id=g.customer.id,
        company_id=company.id
    ).populate_existing()

    if lock:
        user_query = user_query.with_for_update()

    user = user_query.first()

    if not can_manage_company_billing(user):
        abort(403)

    raw = session.get('customer_session')

    if not raw:
        abort(401)

    active_session = CustomerSession.query.filter_by(
        id=digest(raw),
        customer_id=user.id
    ).populate_existing().first()

    if (
        not active_session
        or active_session.expires <= now()
    ):
        abort(401)

    g.customer = user

    return user, company


# =========================================================
# COMPANY BILLING ACCOUNT
# =========================================================

def get_company_billing_account(
    company,
    actor,
    create=False,
    lock=False
):

    if (
        not can_manage_company_billing(actor)
        or actor.company_id != company.id
    ):
        abort(403)

    if create or lock:

        company = Company.query.filter_by(
            id=company.id
        ).populate_existing().with_for_update().one()

    query = BillingAccount.query.filter_by(
        company_id=company.id
    )

    if create or lock:
        query = query.with_for_update()

    account = query.first()

    if not account and create:

        owner = Customer.query.filter_by(
            company_id=company.id,
            role='owner'
        ).first()

        billing_email = (
            owner.email
            if owner and owner.email
            else actor.email
        )

        account = BillingAccount(

            company_id=company.id,

            customer_id=None,

            billing_email=billing_email

        )

        db.session.add(account)
        db.session.flush()

    if account and (
        account.company_id != company.id
        or account.customer_id is not None
    ):

        raise ValueError(
            'Invalid company billing account ownership.'
        )

    return account


# =========================================================
# STRIPE COMPANY CUSTOMER
# =========================================================

def ensure_stripe_company_customer(
    account,
    company
):

    if (
        not account
        or account.company_id != company.id
        or account.customer_id is not None
    ):

        raise ValueError(
            'Invalid company billing account.'
        )

    client = stripe_client()

    if account.stripe_customer_id:

        customer = client.v1.customers.retrieve(
            account.stripe_customer_id
        )

        if getattr(customer, 'deleted', False):

            raise ValueError(
                'The Stripe company customer was deleted.'
            )

        metadata = customer.metadata.to_dict()

        if (
            metadata.get('guardian_company_id')
            != company.id

            or metadata.get('guardian_account_type')
            != 'company'
        ):

            raise ValueError(
                'Stripe company ownership could not be verified.'
            )

        return customer.id

    customer = client.v1.customers.create(

        {

            'name': company.name,

            'email': account.billing_email,

            'metadata': {

                'guardian_account_type': 'company',

                'guardian_company_id': company.id

            }

        },

        options={

            'idempotency_key':
                f'guardian-company-{company.id}'

        }

    )

    account.stripe_customer_id = customer.id

    db.session.flush()

    return customer.id


# =========================================================
# COMPANY PRICING ACCESS
# =========================================================

def can_purchase_company_price(
    user,
    company,
    price
):

    if not can_manage_company_billing(user):
        return False

    if user.company_id != company.id:
        return False

    if not price:
        return False

    if not price.active:
        return False

    if not price.stripe_price_id:
        return False

    if price.billing_type != 'subscription':
        return False

    if price.audience not in ('company', 'both'):
        return False

    if not price.seat_based:
        return False

    if price.minimum_seats < 1:
        return False

    if price.maximum_seats < price.minimum_seats:
        return False

    if is_internal_price(price):

        return is_internal_company(company)

    if not billing_enabled():
        return False

    if not price.visible:
        return False

    product = db.session.get(
        Product,
        price.product
    )

    return bool(
        product
        and product.visible
    )


def available_company_prices(user, company):

    prices = BillingPrice.query.filter_by(

        active=True,

        seat_based=True,

        billing_type='subscription'

    ).filter(

        BillingPrice.audience.in_(
            ('company', 'both')
        )

    ).order_by(

        BillingPrice.product.asc(),

        BillingPrice.amount.asc()

    ).all()

    return [

        price

        for price in prices

        if can_purchase_company_price(
            user,
            company,
            price
        )

    ]


# =========================================================
# SEAT QUANTITY VALIDATION
# =========================================================

def validate_company_quantity(price, quantity):

    if not price or not price.seat_based:

        raise ValueError(
            'This pricing plan does not support seats.'
        )

    if isinstance(quantity, bool):

        raise ValueError(
            'Enter a valid number of seats.'
        )

    raw = str(quantity).strip()

    if not raw.isascii() or not raw.isdigit():

        raise ValueError(
            'Enter a valid whole number of seats.'
        )

    try:

        quantity = int(raw)

    except (TypeError, ValueError, OverflowError):

        raise ValueError(
            'Enter a valid number of seats.'
        )

    if quantity < price.minimum_seats:

        raise ValueError(
            f'This plan requires at least '
            f'{price.minimum_seats} seats.'
        )

    if quantity > price.maximum_seats:

        raise ValueError(
            f'This plan supports a maximum of '
            f'{price.maximum_seats} seats.'
        )

    return quantity


# =========================================================
# PRICE CALCULATIONS
# =========================================================

def company_price_total(price, quantity):

    quantity = validate_company_quantity(
        price,
        quantity
    )

    return price.amount * quantity


# =========================================================
# DUPLICATE COMPANY LICENSE PROTECTION
# =========================================================

def has_existing_company_paid_license(company, price):

    licenses = License.query.filter_by(

        company_id=company.id,

        product=price.product,

        source='stripe',

        revoked=False

    ).all()

    return any(

        license.expires is None
        or license.expires > now()

        for license in licenses

    )


# =========================================================
# COMPANY PAYMENT READINESS
# =========================================================

def company_payment_processing_ready():

    return bool(

        current_app.config.get(
            'GUARDIAN_PAYMENT_PROCESSING_READY',
            False
        )

        and

        current_app.config.get(
            'GUARDIAN_COMPANY_PAYMENT_PROCESSING_READY',
            False
        )

    )


# =========================================================
# COMPANY STRIPE CHECKOUT
# =========================================================

@accounts.post('/company/billing/checkout/<int:price_id>')
@limiter.limit('10 per minute')
def company_billing_start_checkout(price_id):

    user, company = require_company_billing(
        lock=True
    )

    price = BillingPrice.query.filter_by(

        id=price_id

    ).populate_existing().with_for_update().first_or_404()

    if not can_purchase_company_price(
        user,
        company,
        price
    ):

        abort(403)

    # Fail closed until company payment processing
    # and the required return routes are available.

    required_endpoints = (

        'accounts.company_billing_store',

        'accounts.company_billing_success',

        'accounts.company_billing_cancel'

    )

    if (

        not company_payment_processing_ready()

        or any(

            endpoint not in current_app.view_functions

            for endpoint in required_endpoints

        )

    ):

        abort(
            503,
            description=(
                'Company checkout is not ready '
                'to accept payments yet.'
            )
        )

    from logistics_signup import checkout_context, checkout_return, mark_checkout
    app_signup = checkout_context(user, price, "entrak")

    try:

        # Validate the requested seat quantity.

        quantity = validate_company_quantity(

            price,

            request.form.get('quantity', '')

        )


        # Obtain the company-owned billing account.

        account = get_company_billing_account(

            company,

            user,

            create=True,

            lock=True

        )


        # Prevent duplicate product subscriptions.

        if has_existing_subscription(
            account,
            price
        ):

            raise ValueError(
                'Your company already has a subscription '
                'for this product. Manage your existing '
                'subscription to purchase additional seats.'
            )


        if has_existing_company_paid_license(
            company,
            price
        ):

            raise ValueError(
                'Your company already has a paid '
                'license for this product.'
            )


        client = stripe_client()


        # Check for an existing unfinished checkout.

        previous = existing_checkout(
            account,
            price
        )

        if previous:

            if not previous.stripe_session_id:

                raise ValueError(
                    'A previous company checkout is '
                    'awaiting reconciliation. '
                    'Please contact support.'
                )


            remote = client.v1.checkout.sessions.retrieve(

                previous.stripe_session_id

            )


            if remote.customer != account.stripe_customer_id:

                raise ValueError(
                    'Previous checkout ownership '
                    'could not be verified.'
                )


            if remote.status == 'open':

                if (
                    previous.billing_price_id != price.id

                    or

                    previous.quantity != quantity
                ):

                    raise ValueError(
                        'Your company already has an open '
                        'checkout with a different pricing '
                        'plan or seat quantity.'
                    )


                if not remote.url:

                    raise ValueError(
                        'The existing company checkout '
                        'is unavailable.'
                    )


                if app_signup:
                    mark_checkout("entrak", user, previous)
                db.session.commit()

                return redirect(
                    remote.url,
                    code=303
                )


            if remote.status == 'complete':

                previous.status = 'awaiting_payment'

                db.session.commit()

                flash(
                    'Your previous company checkout '
                    'is awaiting payment confirmation.'
                )

                if app_signup:
                    return redirect(url_for('accounts.company_billing_success', session_id=previous.stripe_session_id, app_signup="entrak"), 303)
                return redirect(

                    url_for(
                        'accounts.company_billing_store'
                    )

                )


            if remote.status == 'expired':

                previous.status = 'expired'

            else:

                raise ValueError(
                    'The previous company checkout '
                    'could not be verified.'
                )


        # Verify that Guardian and Stripe agree
        # on the configured subscription price.

        verify_stripe_price(price)


        # Obtain the Stripe customer belonging
        # to the company, not the administrator.

        stripe_customer_id = ensure_stripe_company_customer(

            account,

            company

        )


        # Create a persistent local checkout record.

        checkout = BillingCheckout(

            billing_account_id=account.id,

            billing_price_id=price.id,

            initiated_by=user.id,

            quantity=quantity,

            status='pending',

            idempotency_key=(

                'guardian-company-checkout-'

                + secrets.token_hex(24)

            )

        )

        db.session.add(checkout)
        db.session.flush()


        if app_signup:
            mark_checkout("entrak", user, checkout)

        checkout_id = checkout.id

        checkout_key = checkout.idempotency_key


        # Store ownership and purchase information
        # on both the Checkout Session and Subscription.

        metadata = {

            'guardian_account_type': 'company',

            'guardian_checkout_id': str(checkout.id),

            'guardian_company_id': company.id,

            'guardian_customer_id': user.id,

            'guardian_billing_account_id': str(account.id),

            'guardian_price_id': str(price.id),

            'guardian_product': price.product,

            'guardian_quantity': str(quantity)

        }


        expires_at = int(

            (

                datetime.now(timezone.utc)

                + timedelta(minutes=45)

            ).timestamp()

        )


        params = {

            'mode': 'subscription',

            'customer': stripe_customer_id,

            'client_reference_id': str(checkout.id),

            'line_items': [

                {

                    'price': price.stripe_price_id,

                    'quantity': quantity

                }

            ],

            'metadata': metadata,

            'subscription_data': {

                'metadata': metadata

            },

            'success_url': (

                PUBLIC_BASE_URL

                + url_for(
                    'accounts.company_billing_success'
                )

                + '?session_id={CHECKOUT_SESSION_ID}'
                + ("&app_signup=entrak" if app_signup else "")

            ),

            'cancel_url': (

                PUBLIC_BASE_URL

                + (checkout_return("entrak") if app_signup else url_for(
                    'accounts.company_billing_cancel'
                ))

            ),

            # Shared coupon validation will be
            # implemented before enabling discounts.

            'allow_promotion_codes': True,

            'expires_at': expires_at

        }


        checkout.expires = stripe_datetime(
            expires_at
        )


        # Persist the checkout before contacting Stripe.

        db.session.commit()


        remote = client.v1.checkout.sessions.create(

            params,

            options={

                'idempotency_key': checkout_key

            }

        )


        # Update the persistent checkout record.

        checkout = BillingCheckout.query.filter_by(

            id=checkout_id

        ).with_for_update().first_or_404()


        if (

            checkout.stripe_session_id

            and checkout.stripe_session_id != remote.id

        ):

            raise ValueError(
                'Company checkout session mismatch.'
            )


        checkout.stripe_session_id = remote.id

        checkout.expires = stripe_datetime(
            remote.expires_at
        )


        if checkout.status == 'pending':

            checkout.status = 'open'


        db.session.commit()


        if not remote.url:

            raise ValueError(
                'Stripe did not return a company '
                'checkout URL.'
            )


        return redirect(
            remote.url,
            code=303
        )


    except ValueError as exc:

        db.session.rollback()

        flash(str(exc))


    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Guardian company checkout creation failed.'
        )

        flash(
            'Company checkout could not be started. '
            'Please contact support if the issue continues.'
        )


    if app_signup:
        return redirect(checkout_return("entrak"), 303)

    return redirect(

        url_for(
            'accounts.company_billing_store'
        )

    )


# =========================================================
# COMPANY CHECKOUT SUCCESS
# =========================================================

@accounts.get('/company/billing/success')
@limiter.limit('60 per minute')
def company_billing_success():

    if not g.customer:

        return redirect(
            url_for('accounts.signin')
        )

    user, company = require_company_billing()

    stripe_session_id = request.args.get(
        'session_id', ''
    ).strip()

    if (
        not stripe_session_id
        or len(stripe_session_id) > 255
    ):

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

            BillingAccount.company_id
            == company.id,

            BillingAccount.customer_id.is_(None)

        )

        .first_or_404()

    )

    price = db.session.get(
        BillingPrice,
        checkout.billing_price_id
    )

    if not price:
        abort(404)

    product = db.session.get(
        Product,
        price.product
    )

    product_name = (

        product.data.get('name')
        or product.data.get('title')
        or product.slug

        if product

        else price.product

    )

    from logistics_signup import success_response
    app_response = success_response(user, checkout, price)
    if app_response is not None:
        return app_response

    return render_template(

        'company_billing_success.html',

        company=company,

        checkout=checkout,

        price=price,

        product_name=product_name

    )


# =========================================================
# COMPANY CHECKOUT CANCEL
# =========================================================

@accounts.get('/company/billing/cancel')
@limiter.limit('60 per minute')
def company_billing_cancel():

    if not g.customer:

        return redirect(
            url_for('accounts.signin')
        )

    user, company = require_company_billing()

    flash(

        'You returned from company checkout. '
        'You can resume your existing checkout '
        'from the company billing page.'

    )

    return redirect(

        url_for(
            'accounts.company_billing_store'
        )

    )


# =========================================================
# COMPANY BILLING DASHBOARD CONFIGURATION
# =========================================================

COMPANY_BILLING_PAGE_SIZE = 10

COMPANY_ONGOING_STATUSES = (

    'active',

    'trialing',

    'past_due',

    'unpaid',

    'incomplete',

    'paused'

)

COMPANY_BILLING_STATUS_FILTERS = (

    'ongoing',

    'all',

    'active',

    'trialing',

    'past_due',

    'canceled',

    'unpaid',

    'paused',

    'incomplete',

    'incomplete_expired'

)


# =========================================================
# COMPANY SUBSCRIPTION QUERY
# =========================================================

def company_subscription_query(account):

    return db.session.query(

        BillingSubscription,

        BillingSubscriptionItem,

        BillingPrice,

        Product,

        License

    ).join(

        BillingSubscriptionItem,

        BillingSubscriptionItem.subscription_id
        == BillingSubscription.id

    ).join(

        BillingPrice,

        BillingPrice.id
        == BillingSubscriptionItem.billing_price_id

    ).outerjoin(

        Product,

        Product.slug == BillingPrice.product

    ).outerjoin(

        License,

        License.id == BillingSubscriptionItem.license_id

    ).filter(

        BillingSubscription.billing_account_id
        == (account.id if account else -1)

    )


# =========================================================
# COMPANY SUBSCRIPTION SEARCH
# =========================================================

def filter_company_subscriptions(
    query,
    search='',
    status='ongoing'
):

    if status == 'ongoing':

        query = query.filter(

            BillingSubscription.status.in_(
                COMPANY_ONGOING_STATUSES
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


# =========================================================
# COMPANY ASSIGNED SEAT COUNTS
# =========================================================

def company_assignment_counts(company, license_ids):

    if not license_ids:

        return {}


    rows = db.session.query(

        Assignment.license_id,

        func.count(Assignment.customer_id)

    ).join(

        License,

        License.id == Assignment.license_id

    ).filter(

        License.company_id == company.id,

        Assignment.license_id.in_(license_ids)

    ).group_by(

        Assignment.license_id

    ).all()


    return {

        license_id: count

        for license_id, count in rows

    }


# =========================================================
# COMPANY BILLING STATISTICS
# =========================================================

def company_billing_statistics(account, company):

    stats = {

        'active_subscriptions': 0,

        'attention_required': 0,

        'purchased_seats': 0,

        'assigned_seats': 0,

        'available_seats': 0,

        'monthly_cost': 0

    }


    if not account:

        return stats


    rows = company_subscription_query(account).filter(

        BillingSubscription.status.in_(
            COMPANY_ONGOING_STATUSES
        )

    ).all()


    license_ids = {

        license.id

        for subscription, item, price, product, license
        in rows

        if license and license.company_id == company.id

    }


    assignments = company_assignment_counts(

        company,

        license_ids

    )


    active_subscription_ids = set()

    attention_subscription_ids = set()

    counted_license_ids = set()


    for subscription, item, price, product, license in rows:

        if subscription.status in (

            'past_due',

            'unpaid',

            'incomplete',

            'paused'

        ):

            attention_subscription_ids.add(
                subscription.id
            )


        if (

            subscription.status in ('active', 'trialing')

            and item.active

        ):

            active_subscription_ids.add(
                subscription.id
            )


            if (

                price.currency == 'usd'

                and price.billing_type == 'subscription'

            ):

                monthly_amount = (

                    price.amount * item.quantity

                )


                if price.interval == 'year':

                    monthly_amount /= (
                        12 * price.interval_count
                    )

                elif price.interval == 'month':

                    monthly_amount /= price.interval_count

                else:

                    monthly_amount = 0


                stats['monthly_cost'] += monthly_amount


        # Count only currently usable company licenses.

        if (

            license

            and license.company_id == company.id

            and license.id not in counted_license_ids

            and not license.revoked

            and not license.suspended

            and (

                license.expires is None

                or license.expires > now()

            )

        ):

            counted_license_ids.add(license.id)

            assigned = assignments.get(
                license.id,
                0
            )

            stats['purchased_seats'] += license.seat_count

            stats['assigned_seats'] += assigned

            stats['available_seats'] += max(

                0,

                license.seat_count - assigned

            )


    stats['active_subscriptions'] = len(
        active_subscription_ids
    )

    stats['attention_required'] = len(
        attention_subscription_ids
    )

    stats['monthly_cost'] = round(

        stats['monthly_cost'] / 100,

        2

    )


    return stats


# =========================================================
# AVAILABLE COMPANY PLANS
# =========================================================

def company_available_plans(user, company, account):

    plans = []


    for price in available_company_prices(user, company):

        if account and has_existing_subscription(

            account,

            price

        ):

            continue


        if has_existing_company_paid_license(

            company,

            price

        ):

            continue


        product = db.session.get(

            Product,

            price.product

        )


        plans.append({

            'price': price,

            'product': product,

            'product_name': (

                billing_product_name(product)

                if product

                else price.product

            )

        })


    return plans


def filter_company_plans(plans, search):

    search = search.strip().casefold()


    if not search:

        return plans


    return [

        row

        for row in plans

        if search in ' '.join([

            row['product_name'],

            row['price'].name,

            row['price'].product

        ]).casefold()

    ]


# =========================================================
# COMPANY BILLING DASHBOARD
# =========================================================

@accounts.get('/company/billing')
@limiter.limit('60 per minute')
def company_billing_store():

    if not g.customer:

        return redirect(

            url_for('accounts.signin')

        )


    user, company = require_company_billing()

    from company_seats import (
        can_manage_seats,
        seat_execution_enabled
    )

    seat_management_available = can_manage_seats(company)

    seat_payment_available = (
        seat_management_available
        and seat_execution_enabled()
    )


    account = get_company_billing_account(

        company,

        user,

        create=False

    )


    # Subscription search and filters.

    search = request.args.get(

        'q',

        ''

    ).strip()[:150]


    status = request.args.get(

        'status',

        'ongoing'

    ).strip()


    if status not in COMPANY_BILLING_STATUS_FILTERS:

        status = 'ongoing'


    requested_page = max(

        1,

        request.args.get('page', 1, type=int)

    )


    # Available plan search and pagination.

    plan_search = request.args.get(

        'plan_q',

        ''

    ).strip()[:150]


    requested_plan_page = max(

        1,

        request.args.get('plan_page', 1, type=int)

    )


    # Obtain company billing statistics.

    stats = company_billing_statistics(

        account,

        company

    )


    # Obtain filtered subscriptions.

    query = company_subscription_query(account)

    query = filter_company_subscriptions(

        query,

        search,

        status

    )


    total = query.count()


    pagination = billing_pagination(

        total,

        requested_page

    )


    rows = query.order_by(

        case(

            (

                BillingSubscription.status.in_(
                    COMPANY_ONGOING_STATUSES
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

        COMPANY_BILLING_PAGE_SIZE

    ).all()


    # Obtain assigned seat counts in one query.

    license_ids = {

        license.id

        for subscription, item, price, product, license
        in rows

        if license and license.company_id == company.id

    }


    assignments = company_assignment_counts(

        company,

        license_ids

    )


    subscriptions = []


    for subscription, item, price, product, license in rows:

        # Never display another account's license.

        if license and license.company_id != company.id:

            license = None


        assigned = (

            assignments.get(license.id, 0)

            if license

            else 0

        )


        licensed_seats = (

            license.seat_count

            if license

            else 0

        )


        license_active = bool(

            license

            and not license.revoked

            and not license.suspended

            and (

                license.expires is None

                or license.expires > now()

            )

        )


        subscriptions.append({

            'subscription': subscription,

            'item': item,

            'price': price,

            'product': product,

            'license': license,

            'product_name': (

                billing_product_name(product)

                if product

                else price.product

            ),

            'purchased_seats': item.quantity,

            'licensed_seats': licensed_seats,

            'assigned_seats': assigned,

            'available_seats': (

                max(0, licensed_seats - assigned)

                if license_active

                else 0

            ),

            'license_active': license_active,

            'total_amount': (

                price.amount * item.quantity

            )

        })


    # Available company pricing plans.

    plans = company_available_plans(

        user,

        company,

        account

    )


    plans = filter_company_plans(

        plans,

        plan_search

    )


    plan_pagination = billing_pagination(

        len(plans),

        requested_plan_page

    )


    plan_offset = plan_pagination['offset']


    plans = plans[

        plan_offset:

        plan_offset + COMPANY_BILLING_PAGE_SIZE

    ]


    return render_template(

        'company_billing.html',

        company=company,

        u=user,

        billing_account=account,

        subscriptions=subscriptions,

        plans=plans,

        billing_stats=stats,

        search=search,

        status=status,

        pagination=pagination,

        plan_search=plan_search,

        plan_pagination=plan_pagination,

        internal_tester=is_internal_company(company),

        public_checkout=billing_enabled(),

        payment_ready=company_payment_processing_ready(),

        seat_management_available=seat_management_available,
    
        seat_payment_available=seat_payment_available

    )


# =========================================================
# COMPANY BILLING SEARCH SUGGESTIONS
# =========================================================

@accounts.get('/company/billing/suggestions')
@limiter.limit('120 per minute')
def company_billing_suggestions():

    from flask import jsonify


    user, company = require_company_billing()


    search = request.args.get(

        'q',

        ''

    ).strip()[:150]


    search_type = request.args.get(

        'type',

        'subscriptions'

    )


    status = request.args.get(

        'status',

        'ongoing'

    )


    if status not in COMPANY_BILLING_STATUS_FILTERS:

        status = 'ongoing'


    if len(search) < 2:

        return jsonify({

            'suggestions': []

        })


    account = get_company_billing_account(

        company,

        user,

        create=False

    )


    suggestions = []

    seen = set()


    def add_suggestion(value, label, detail):

        key = value.casefold()


        if key in seen:

            return


        seen.add(key)


        suggestions.append({

            'value': value,

            'label': label,

            'detail': detail

        })


    if search_type == 'subscriptions':

        query = company_subscription_query(account)


        rows = filter_company_subscriptions(

            query,

            search,

            status

        ).limit(50).all()


        for subscription, item, price, product, license in rows:

            name = (

                billing_product_name(product)

                if product

                else price.product

            )


            add_suggestion(

                name,

                name,

                f'{item.quantity} seats'

            )


            add_suggestion(

                price.name,

                price.name,

                name

            )


            if len(suggestions) >= 8:

                break


    elif search_type == 'plans':

        plans = company_available_plans(

            user,

            company,

            account

        )


        plans = filter_company_plans(

            plans,

            search

        )


        for row in plans:

            price = row['price']

            name = row['product_name']


            add_suggestion(

                name,

                name,

                'Company software'

            )


            add_suggestion(

                price.name,

                price.name,

                name

            )


            if len(suggestions) >= 8:

                break


    else:

        abort(400)


    response = jsonify({

        'suggestions': suggestions[:8]

    })


    response.headers['Cache-Control'] = 'no-store'


    return response


# =========================================================
# COMPANY STRIPE CUSTOMER PORTAL
# =========================================================

@accounts.post('/company/billing/portal')
@limiter.limit('10 per minute')
def company_billing_portal():

    user, company = require_company_billing(lock=True)

    try:

        account = get_company_billing_account(
            company,
            user,
            create=False,
            lock=True
        )

        if not account or not account.stripe_customer_id:

            db.session.rollback()

            flash(
                'Your company does not have a billing account yet.'
            )

            return redirect(
                url_for('accounts.company_billing_store')
            )

        configuration_id = os.getenv(
            'STRIPE_COMPANY_PORTAL_CONFIGURATION_ID',
            ''
        ).strip()

        if not configuration_id.startswith('bpc_'):

            raise ValueError(
                'Invalid company Stripe portal configuration.'
            )

        client = stripe_client()

        # Verify Stripe customer ownership.

        customer = client.v1.customers.retrieve(
            account.stripe_customer_id
        )

        if getattr(customer, 'deleted', False):

            raise ValueError(
                'Company Stripe customer no longer exists.'
            )

        metadata = customer.metadata.to_dict()

        if (
            metadata.get('guardian_account_type') != 'company'
            or metadata.get('guardian_company_id') != company.id
        ):

            raise ValueError(
                'Company Stripe customer ownership mismatch.'
            )

        # Verify the company portal configuration.

        configuration = (
            client.v1.billing_portal.configurations.retrieve(
                configuration_id
            )
        )

        if not configuration.active:

            raise ValueError(
                'Company Stripe portal configuration is inactive.'
            )

        configuration_metadata = (
            configuration.metadata.to_dict()
        )

        if (
            configuration_metadata.get(
                'guardian_account_type'
            ) != 'company'
        ):

            raise ValueError(
                'Incorrect Stripe portal configuration.'
            )

        features = configuration.features.to_dict()

        # Seat changes must be handled through Guardian.

        if features.get(
            'subscription_update', {}
        ).get('enabled', False):

            raise ValueError(
                'Company portal subscription modifications '
                'must remain disabled.'
            )

        cancellation = features.get(
            'subscription_cancel',
            {}
        )

        if (
            not cancellation.get('enabled')
            or cancellation.get('mode') != 'immediately'
            or cancellation.get('proration_behavior') != 'none'
        ):

            raise ValueError(
                'Company portal cancellation policy mismatch.'
            )

        # Create the Stripe portal session.

        portal = client.v1.billing_portal.sessions.create(
            {
                'customer': account.stripe_customer_id,

                'configuration': configuration_id,

                'return_url': (
                    PUBLIC_BASE_URL
                    + url_for('accounts.company_billing_store')
                )
            }
        )

        if not portal.url:

            raise ValueError(
                'Stripe did not return a billing portal URL.'
            )

        db.session.commit()

        return redirect(
            portal.url,
            code=303
        )

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Guardian company billing portal creation failed.'
        )

        flash(
            'Company billing management is temporarily '
            'unavailable. Please try again shortly.'
        )

        return redirect(
            url_for('accounts.company_billing_store')
        )
