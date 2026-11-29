
"""Guardian Development Stripe webhook processing."""

import os

from datetime import datetime, timezone, timedelta

import stripe

from flask import (
    request,
    jsonify,
    current_app
)

from sqlalchemy.dialects.postgresql import insert

from management import db, api, csrf

from accounts import Customer, Company

from billing import (
    BillingAccount,
    BillingPrice,
    BillingCheckout,
    BillingSubscription,
    BillingSubscriptionItem,
    BillingWebhookEvent,
    stripe_client,
    grace_period_hours,
    now
)

from licensing import License, snapshot, record
from flask import g

# =========================================================
# STRIPE CONFIGURATION
# =========================================================

def stripe_live_mode():

    key = os.getenv('STRIPE_SECRET_KEY', '')

    if key.startswith(('sk_live_', 'rk_live_')):
        return True

    if key.startswith(('sk_test_', 'rk_test_')):
        return False

    raise RuntimeError(
        'Stripe API key is not configured correctly.'
    )


def stripe_datetime(value):

    if not value:
        return None

    return datetime.fromtimestamp(
        value,
        timezone.utc
    ).replace(tzinfo=None)


def stripe_dict(value):

    if value is None:
        return {}

    if hasattr(value, 'to_dict'):
        return value.to_dict()

    return dict(value)


def stripe_id(value):

    if isinstance(value, str):
        return value

    if value:

        return stripe_dict(value).get('id')

    return None


# =========================================================
# WEBHOOK EVENT REGISTRATION
# =========================================================

def register_event(event):

    event_object = event['data']['object']

    statement = insert(
        BillingWebhookEvent.__table__
    ).values(

        stripe_event_id=event['id'],

        event_type=event['type'],

        object_id=event_object.get('id'),

        stripe_created=stripe_datetime(
            event.get('created')
        ),

        livemode=event['livemode'],

        status='pending',

        attempts=0,

        received=now()

    ).on_conflict_do_nothing(

        index_elements=['stripe_event_id']

    )

    db.session.execute(statement)

    db.session.commit()


def lock_event(event_id):

    return BillingWebhookEvent.query.filter_by(
        stripe_event_id=event_id
    ).with_for_update().one()


# =========================================================
# CHECKOUT VALIDATION
# =========================================================

def find_checkout(metadata):

    checkout_id = metadata.get(
        'guardian_checkout_id'
    )

    if not checkout_id:
        return None

    try:

        checkout_id = int(checkout_id)

    except (TypeError, ValueError):

        raise ValueError(
            'Invalid Guardian checkout reference.'
        )

    return BillingCheckout.query.filter_by(
        id=checkout_id
    ).with_for_update().first()


def validate_checkout(checkout, metadata, customer_id):

    account = BillingAccount.query.filter_by(
        id=checkout.billing_account_id
    ).with_for_update().one()

    price = db.session.get(
        BillingPrice,
        checkout.billing_price_id
    )

    if not price:

        raise ValueError(
            'Guardian pricing plan was not found.'
        )


    # Verify that the billing account belongs
    # to exactly one account type.

    if bool(account.customer_id) == bool(account.company_id):

        raise ValueError(
            'Invalid Guardian billing account ownership.'
        )


    # Verify Stripe customer ownership.

    if (
        not customer_id
        or account.stripe_customer_id != customer_id
    ):

        raise ValueError(
            'Stripe customer ownership mismatch.'
        )


    if price.billing_type != 'subscription':

        raise ValueError(
            'Unexpected billing plan type.'
        )


    # Metadata shared by both account types.

    expected = {

        'guardian_checkout_id': str(checkout.id),

        'guardian_billing_account_id': str(account.id),

        'guardian_price_id': str(price.id),

        'guardian_product': price.product

    }


    # =====================================================
    # COMPANY SUBSCRIPTION
    # =====================================================

    if account.company_id:

        company = db.session.get(
            Company,
            account.company_id
        )

        if not company:

            raise ValueError(
                'Guardian company no longer exists.'
            )


        if not price.seat_based:

            raise ValueError(
                'Company subscription requires seat-based pricing.'
            )


        if price.audience not in ('company', 'both'):

            raise ValueError(
                'Invalid company pricing plan.'
            )


        if not 1 <= checkout.quantity <= 100000:

            raise ValueError(
                'Invalid company subscription quantity.'
            )


        expected.update({

            'guardian_account_type': 'company',

            'guardian_company_id': account.company_id,

            'guardian_customer_id': checkout.initiated_by,

            'guardian_quantity': str(checkout.quantity)

        })


    # =====================================================
    # PERSONAL SUBSCRIPTION
    # =====================================================

    else:

        if checkout.initiated_by != account.customer_id:

            raise ValueError(
                'Checkout account ownership mismatch.'
            )


        if checkout.quantity != 1:

            raise ValueError(
                'Invalid personal subscription quantity.'
            )


        if not db.session.get(
            Customer,
            account.customer_id
        ):

            raise ValueError(
                'Guardian customer no longer exists.'
            )


        if metadata.get('guardian_account_type') not in (
            None,
            'personal'
        ):

            raise ValueError(
                'Invalid personal account metadata.'
            )


        if metadata.get('guardian_company_id'):

            raise ValueError(
                'Unexpected company ownership metadata.'
            )


        expected.update({

            'guardian_customer_id': account.customer_id

        })


    # =====================================================
    # FINAL METADATA VALIDATION
    # =====================================================

    for key, value in expected.items():

        if metadata.get(key) != value:

            raise ValueError(
                f'Checkout metadata mismatch: {key}'
            )


    return account, price



# =========================================================
# SUBSCRIPTION SYNCHRONIZATION
# =========================================================

def synchronize_subscription(subscription_id):

    client = stripe_client()

    # Serialize processing for this checkout before retrieving
    # the latest subscription state.

    initial = stripe_dict(
        client.v1.subscriptions.retrieve(
            subscription_id
        )
    )

    metadata = initial.get('metadata') or {}

    checkout = find_checkout(metadata)

    if not checkout:

        existing = BillingSubscription.query.filter_by(
            stripe_subscription_id=subscription_id
        ).first()

        if existing:

            raise ValueError(
                'Known subscription has missing checkout metadata.'
            )

        if metadata.get('guardian_checkout_id'):

            raise ValueError(
                'Guardian checkout record was not found.'
            )

        # Unrelated Stripe subscriptions are ignored.
        return None

    # Retrieve again after acquiring the checkout lock.
    # This reduces out-of-order webhook state problems.

    remote = stripe_dict(
        client.v1.subscriptions.retrieve(
            subscription_id
        )
    )

    metadata = remote.get('metadata') or {}

    account, price = validate_checkout(

        checkout,

        metadata,

        stripe_id(remote.get('customer'))

    )

    if (
        checkout.stripe_subscription_id
        and checkout.stripe_subscription_id != subscription_id
    ):

        raise ValueError(
            'Checkout is linked to a different subscription.'
        )

    items = remote.get('items', {}).get('data', [])

    if len(items) != 1:

        raise ValueError(
            'Expected exactly one subscription item.'
        )

    remote_item = items[0]

    remote_price = remote_item.get('price') or {}

    if stripe_id(remote_price) != price.stripe_price_id:

        raise ValueError(
            'Subscription price mismatch.'
        )

    if remote_item.get('quantity') != checkout.quantity:

        raise ValueError(
            'Subscription quantity mismatch.'
        )

    period_start = stripe_datetime(

        remote_item.get('current_period_start')
        or remote.get('current_period_start')

    )

    period_end = stripe_datetime(

        remote_item.get('current_period_end')
        or remote.get('current_period_end')

    )

    subscription = BillingSubscription.query.filter_by(

        stripe_subscription_id=subscription_id

    ).with_for_update().first()

    if not subscription:

        subscription = BillingSubscription(

            billing_account_id=account.id,

            stripe_subscription_id=subscription_id

        )

        db.session.add(subscription)

        db.session.flush()

    elif subscription.billing_account_id != account.id:

        raise ValueError(
            'Subscription billing account mismatch.'
        )

    subscription.status = remote['status']

    subscription.current_period_start = period_start

    subscription.current_period_end = period_end

    subscription.cancel_at_period_end = bool(
        remote.get('cancel_at_period_end')
    )

    subscription.cancel_at = stripe_datetime(
        remote.get('cancel_at')
    )

    subscription.canceled_at = stripe_datetime(
        remote.get('canceled_at')
    )

    subscription.ended_at = stripe_datetime(
        remote.get('ended_at')
    )

    subscription.last_invoice_id = stripe_id(
        remote.get('latest_invoice')
    )

    subscription.last_synced = now()

    item = BillingSubscriptionItem.query.filter_by(

        stripe_item_id=remote_item['id']

    ).with_for_update().first()

    if not item:

        item = BillingSubscriptionItem(

            subscription_id=subscription.id,

            billing_price_id=price.id,

            stripe_item_id=remote_item['id'],

            quantity=checkout.quantity

        )

        db.session.add(item)

        db.session.flush()

    elif (

        item.subscription_id != subscription.id

        or item.billing_price_id != price.id

    ):

        raise ValueError(
            'Subscription item ownership mismatch.'
        )

    item.current_period_start = period_start

    item.current_period_end = period_end

    item.active = subscription.status in (

        'active',

        'trialing',

        'past_due'

    )

    checkout.stripe_subscription_id = subscription_id

    if checkout.status in ('pending', 'open'):

        checkout.status = 'awaiting_payment'

    return {

        'checkout': checkout,

        'account': account,

        'price': price,

        'subscription': subscription,

        'item': item,

        'remote': remote

    }


# =========================================================
# LICENSE MANAGEMENT
# =========================================================

def get_linked_license(context):

    item = context['item']

    account = context['account']

    price = context['price']


    if not item.license_id:

        return None


    license = License.query.filter_by(

        id=item.license_id

    ).with_for_update().one()


    # Verify the license belongs to the correct
    # billing account and software product.

    if (

        license.source != 'stripe'

        or license.kind != 'subscription'

        or license.customer_id != account.customer_id

        or license.company_id != account.company_id

        or license.product != price.product

    ):

        raise ValueError(
            'Linked license ownership mismatch.'
        )


    # Personal licenses must always have one seat.

    if account.customer_id:

        if license.seat_count != 1:

            raise ValueError(
                'Invalid personal license seat count.'
            )


    # Company seat quantities must match the
    # currently supported fixed subscription quantity.

    if account.company_id:

        if license.seat_count != item.quantity:

            raise ValueError(
                'Company license seat quantity mismatch.'
            )


    return license


def update_license_access(context, allow_create=False):

    subscription = context['subscription']

    item = context['item']

    checkout = context['checkout']

    account = context['account']

    price = context['price']


    license = get_linked_license(context)

    before = snapshot(license) if license else None


    # =====================================================
    # LICENSE SEAT QUANTITY
    # =====================================================

    if account.company_id:

        seat_count = item.quantity

        if not 1 <= seat_count <= 100000:

            raise ValueError(
                'Invalid company license seat count.'
            )

    else:

        seat_count = 1

        if item.quantity != 1:

            raise ValueError(
                'Invalid personal subscription quantity.'
            )


    # =====================================================
    # BILLING ACCESS EXPIRATION
    # =====================================================

    access_until = item.paid_through

    if subscription.status == 'past_due':

        if subscription.grace_until and access_until:

            access_until = max(

                access_until,

                subscription.grace_until

            )

    elif subscription.status not in (
        'active',
        'trialing'
    ):

        access_until = min(

            access_until or now(),

            now()

        )


    created = False


    # =====================================================
    # ISSUE NEW LICENSE
    # =====================================================

    if not license:

        if not allow_create:

            return None


        if not access_until or access_until <= now():

            return None


        if subscription.status not in (
            'active',
            'past_due'
        ):

            return None


        license = License(

            customer_id=account.customer_id,

            company_id=account.company_id,

            product=price.product,

            kind='subscription',

            source='stripe',

            seat_count=seat_count,

            expires=access_until,

            revoked=False,

            suspended=False

        )


        db.session.add(license)

        db.session.flush()


        item.license_id = license.id

        created = True


    # =====================================================
    # UPDATE EXISTING LICENSE
    # =====================================================

    else:

        # Never alter manual administrative flags.
        #
        # Stripe controls billing expiration.
        #
        # Seat quantity changes will be handled
        # by our company seat management system.

        if access_until:

            license.expires = access_until

        elif (

            license.expires is None

            or license.expires > now()

        ):

            license.expires = now()


    checkout.license_id = license.id


    # =====================================================
    # LICENSE AUDIT
    # =====================================================

    after = snapshot(license)


    event_id = getattr(

        g,

        'stripe_billing_event_id',

        None

    )


    event_type = getattr(

        g,

        'stripe_billing_event_type',

        'subscription synchronization'

    )


    if created:

        if account.company_id:

            action = 'Stripe company subscription license issued'

        else:

            action = 'Stripe subscription license issued'


    elif before != after:

        if account.company_id:

            action = 'Stripe company subscription license updated'

        else:

            action = 'Stripe subscription license updated'


    else:

        # Do not create audit entries when
        # nothing actually changed.

        return license


    reason = (

        f'Stripe billing event: {event_type}. '

        f'Subscription status: {subscription.status}. '

        f'Subscription ID: '
        f'{subscription.stripe_subscription_id}. '

        f'Account type: '
        f'{"company" if account.company_id else "personal"}. '

        f'Licensed seats: {seat_count}.'

    )


    record(

        license,

        actor='Stripe Billing',

        action=action,

        actor_type='stripe',

        actor_id=subscription.stripe_subscription_id,

        before=before,

        after=after,

        reason=reason,

        external_event_id=event_id

    )


    return license


# =========================================================
# INVOICE HELPERS
# =========================================================

def invoice_subscription_id(invoice):

    subscription_id = stripe_id(
        invoice.get('subscription')
    )

    if subscription_id:

        return subscription_id

    parent = invoice.get('parent') or {}

    details = parent.get(
        'subscription_details'
    ) or {}

    return stripe_id(
        details.get('subscription')
    )


def invoice_line_item_id(line):

    item_id = stripe_id(
        line.get('subscription_item')
    )

    if item_id:

        return item_id

    parent = line.get('parent') or {}

    details = parent.get(
        'subscription_item_details'
    ) or {}

    return stripe_id(
        details.get('subscription_item')
    )


def invoice_line_price_id(line):

    price_id = stripe_id(
        line.get('price')
    )

    if price_id:

        return price_id

    pricing = line.get('pricing') or {}

    details = pricing.get('price_details') or {}

    return stripe_id(
        details.get('price')
    )


def paid_invoice_period(invoice, context):

    client = stripe_client()

    item = context['item']

    price = context['price']

    lines = client.v1.invoices.line_items.list(
        invoice['id'],
        params={'limit': 100}
    )

    paid_periods = []

    for raw_line in lines.auto_paging_iter():

        line = stripe_dict(raw_line)

        if invoice_line_item_id(line) != item.stripe_item_id:

            continue

        if invoice_line_price_id(line) != price.stripe_price_id:

            continue

        parent = line.get('parent') or {}

        details = parent.get(
            'subscription_item_details'
        ) or {}

        if line.get('proration') or details.get('proration'):

            continue

        if line.get('quantity') != item.quantity:

            continue

        period = line.get('period') or {}

        end = stripe_datetime(
            period.get('end')
        )

        if end:

            paid_periods.append(end)

    if not paid_periods:

        raise ValueError(
            'Paid invoice contains no matching subscription period.'
        )

    return max(paid_periods)


# =========================================================
# SUCCESSFUL PAYMENT
# =========================================================

def handle_invoice_paid(event_object):

    client = stripe_client()

    invoice = stripe_dict(

        client.v1.invoices.retrieve(
            event_object['id']
        )

    )

    if invoice.get('status') != 'paid':

        return

    subscription_id = invoice_subscription_id(
        invoice
    )

    if not subscription_id:

        return

    context = synchronize_subscription(
        subscription_id
    )

    if not context:

        return

    subscription = context['subscription']

    item = context['item']

    checkout = context['checkout']

    account = context['account']

    price = context['price']

    if stripe_id(invoice.get('customer')) != account.stripe_customer_id:

        raise ValueError(
            'Invoice customer mismatch.'
        )

    if invoice.get('currency') != price.currency:

        raise ValueError(
            'Invoice currency mismatch.'
        )

    # Initial implementation does not support free trials,
    # zero-value invoices or promotional credits.

    if invoice.get('amount_paid', 0) <= 0:

        raise ValueError(
            'Invoice does not contain a positive payment.'
        )

    paid_through = paid_invoice_period(
        invoice,
        context
    )

    if item.paid_through:

        item.paid_through = max(

            item.paid_through,

            paid_through

        )

    else:

        item.paid_through = paid_through

    # An older paid invoice must not clear a newer failure.

    if (

        subscription.status == 'active'

        and subscription.last_invoice_id == invoice['id']

    ):

        subscription.payment_failed_at = None

        subscription.grace_until = None

    license = update_license_access(

        context,

        allow_create=True

    )

    if license:

        checkout.status = 'completed'

        if not checkout.completed:

            checkout.completed = now()


# =========================================================
# FAILED PAYMENT
# =========================================================

def handle_invoice_failed(event_object, event_created):

    client = stripe_client()

    invoice = stripe_dict(

        client.v1.invoices.retrieve(
            event_object['id']
        )

    )

    # Ignore stale failure events after successful recovery.

    if invoice.get('status') == 'paid':

        return

    subscription_id = invoice_subscription_id(
        invoice
    )

    if not subscription_id:

        return

    context = synchronize_subscription(
        subscription_id
    )

    if not context:

        return

    subscription = context['subscription']

    item = context['item']

    if stripe_id(invoice.get('customer')) != context['account'].stripe_customer_id:

        raise ValueError(
            'Failed invoice customer mismatch.'
        )

    if subscription.last_invoice_id != invoice['id']:

        return

    if subscription.status not in (
        'past_due',
        'unpaid',
        'incomplete'
    ):

        return

    # Grace is available only to previously paid subscribers.

    if item.paid_through and item.license_id:

        if not subscription.payment_failed_at:

            subscription.payment_failed_at = (

                stripe_datetime(event_created)

                or now()

            )

        if not subscription.grace_until:

            subscription.grace_until = (

                subscription.payment_failed_at

                + timedelta(
                    hours=grace_period_hours()
                )

            )

    update_license_access(context)


# =========================================================
# CHECKOUT EVENTS
# =========================================================

def handle_checkout_event(event_type, event_object):

    client = stripe_client()

    remote = stripe_dict(

        client.v1.checkout.sessions.retrieve(
            event_object['id']
        )

    )

    metadata = remote.get('metadata') or {}

    checkout = find_checkout(metadata)

    if not checkout:

        if metadata.get('guardian_checkout_id'):

            raise ValueError(
                'Checkout reference was not found.'
            )

        return

    account, price = validate_checkout(

        checkout,

        metadata,

        stripe_id(remote.get('customer'))

    )

    if remote.get('mode') != 'subscription':

        raise ValueError(
            'Unexpected Stripe Checkout mode.'
        )

    if (

        checkout.stripe_session_id

        and checkout.stripe_session_id != remote['id']

    ):

        raise ValueError(
            'Stripe Checkout session mismatch.'
        )

    checkout.stripe_session_id = remote['id']

    checkout.expires = stripe_datetime(
        remote.get('expires_at')
    )

    if checkout.status == 'completed':

        return

    if remote.get('status') == 'expired':

        checkout.status = 'expired'

        return

    if event_type == 'checkout.session.async_payment_failed':

        checkout.status = 'failed'

        return

    if remote.get('status') != 'complete':

        return

    subscription_id = stripe_id(
        remote.get('subscription')
    )

    if not subscription_id:

        raise ValueError(
            'Completed checkout has no subscription.'
        )

    checkout.status = 'awaiting_payment'

    context = synchronize_subscription(
        subscription_id
    )

    if not context:

        raise ValueError(
            'Checkout subscription could not be synchronized.'
        )

    # Checkout completion alone never issues a license.
    # The invoice.paid event performs license issuance.


# =========================================================
# SUBSCRIPTION EVENTS
# =========================================================

def handle_subscription_event(event_object):

    context = synchronize_subscription(
        event_object['id']
    )

    if not context:

        return

    update_license_access(context)


# =========================================================
# EVENT DISPATCH
# =========================================================

def process_event(event):

    event_type = event['type']

    event_object = event['data']['object']

    g.stripe_billing_event_id = event['id']

    g.stripe_billing_event_type = event_type

    if event_type in (

        'checkout.session.completed',

        'checkout.session.expired',

        'checkout.session.async_payment_succeeded',

        'checkout.session.async_payment_failed'

    ):

        handle_checkout_event(
            event_type,
            event_object
        )

    elif event_type in (

        'customer.subscription.created',

        'customer.subscription.updated',

        'customer.subscription.deleted'

    ):

        handle_subscription_event(
            event_object
        )

    elif event_type == 'invoice.paid':

        handle_invoice_paid(
            event_object
        )

    elif event_type == 'invoice.payment_failed':

        handle_invoice_failed(

            event_object,

            event.get('created')

        )

    elif event_type in (

        'charge.refunded',

        'charge.dispute.created',

        'charge.dispute.closed'

    ):

        # Do not silently discard financial exceptions.
        # Refund and dispute policies are not implemented yet.

        raise NotImplementedError(
            f'Manual billing review required: {event_type}'
        )

    else:

        return 'ignored'

    return 'processed'


# =========================================================
# WEBHOOK ENDPOINT
# =========================================================

@api.post('/stripe/webhook')
@csrf.exempt
def stripe_webhook():

    webhook_secret = os.getenv(
        'STRIPE_WEBHOOK_SECRET',
        ''
    )

    if not webhook_secret:

        return jsonify({
            'error': 'Webhook is not configured.'
        }), 503

    payload = request.get_data(
        cache=True
    )

    signature = request.headers.get(
        'Stripe-Signature',
        ''
    )

    if not signature:

        return jsonify({
            'error': 'Missing Stripe signature.'
        }), 400

    try:

        verified_event = stripe.Webhook.construct_event(

            payload,

            signature,

            webhook_secret,

            tolerance=300

        )

        event = stripe_dict(
            verified_event
        )

    except (ValueError, stripe.SignatureVerificationError):

        return jsonify({
            'error': 'Invalid webhook signature or payload.'
        }), 400

    try:

        if event['livemode'] != stripe_live_mode():

            return jsonify({
                'error': 'Stripe environment mismatch.'
            }), 400

        register_event(event)

        record = lock_event(
            event['id']
        )

        if record.status in (
            'processed',
            'ignored'
        ):

            db.session.commit()

            return jsonify({
                'received': True,
                'duplicate': True
            })

        record.status = 'processing'

        record.attempts += 1

        record.last_attempt = now()

        record.status = process_event(event)

        record.processed = now()

        record.last_error = None

        db.session.commit()

        return jsonify({
            'received': True
        })

    except Exception as exc:

        db.session.rollback()

        current_app.logger.exception(

            'Stripe webhook processing failed: %s',

            event.get('id')

        )

        try:

            record = lock_event(
                event['id']
            )

            if record.status not in (
                'processed',
                'ignored'
            ):

                record.status = 'failed'

                record.attempts += 1

                record.last_attempt = now()

                record.last_error = (
                    type(exc).__name__
                    + ': '
                    + str(exc)[:1500]
                )

            db.session.commit()

        except Exception:

            db.session.rollback()

            current_app.logger.exception(
                'Could not record Stripe webhook failure.'
            )

        # Stripe will retry unsuccessful deliveries.

        return jsonify({
            'error': 'Webhook processing failed.'
        }), 500
