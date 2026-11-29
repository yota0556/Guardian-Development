
import logging

from datetime import timedelta, timezone

from flask import g

from sqlalchemy import or_

from management import db

from billing import (
    BillingAccount,
    BillingPrice,
    BillingSubscription,
    BillingSubscriptionItem,
    BillingSeatChange,
    BillingWebhookEvent,
    stripe_client,
    reconciliation_interval,
    now
)
from licensing import License

from billing_webhooks import (
    stripe_dict,
    stripe_id,
    stripe_live_mode,
    lock_event,
    process_event,
    synchronize_subscription,
    update_license_access,
    handle_invoice_paid,
    handle_invoice_failed,
    invoice_subscription_id
)


logger = logging.getLogger(
    'guardian.billing.reconciliation'
)


# =========================================================
# RECONCILIATION CONFIGURATION
# =========================================================

MAX_WEBHOOK_ATTEMPTS = 20

WEBHOOK_RETRY_DELAY = 5

WEBHOOK_BATCH_SIZE = 100

SUBSCRIPTION_BATCH_SIZE = 100


RETRYABLE_WEBHOOK_TYPES = (

    'checkout.session.completed',

    'checkout.session.expired',

    'checkout.session.async_payment_succeeded',

    'checkout.session.async_payment_failed',

    'customer.subscription.created',

    'customer.subscription.updated',

    'customer.subscription.deleted',

    'customer.subscription.pending_update_applied',

    'customer.subscription.pending_update_expired',

    'invoice.paid',

    'invoice.payment_failed',

    'charge.refunded',

    'charge.dispute.created',

    'charge.dispute.updated',

    'charge.dispute.closed'

)


# =========================================================
# BILLING AUDIT CONTEXT
# =========================================================

def clear_billing_event_context():

    g.pop(
        'stripe_billing_event_id',
        None
    )

    g.pop(
        'stripe_billing_event_type',
        None
    )


# =========================================================
# FAILED WEBHOOK RECOVERY
# =========================================================

def reconcile_webhook_event(event_id):

    clear_billing_event_context()

    try:

        event = stripe_dict(

            stripe_client().v1.events.retrieve(
                event_id
            )

        )

        if event.get('id') != event_id:

            raise ValueError(
                'Stripe event ID mismatch.'
            )

        if event.get('livemode') != stripe_live_mode():

            raise ValueError(
                'Stripe event environment mismatch.'
            )

        record = lock_event(event_id)

        if record.status in (
            'processed',
            'ignored'
        ):

            db.session.rollback()

            return 'skipped'

        if record.event_type != event.get('type'):

            raise ValueError(
                'Stripe event type mismatch.'
            )

        if record.livemode != event.get('livemode'):

            raise ValueError(
                'Stored event environment mismatch.'
            )

        if record.event_type not in RETRYABLE_WEBHOOK_TYPES:

            db.session.rollback()

            return 'skipped'

        if record.attempts >= MAX_WEBHOOK_ATTEMPTS:

            db.session.rollback()

            return 'skipped'

        record.status = 'processing'

        record.attempts += 1

        record.last_attempt = now()

        record.status = process_event(event)

        record.processed = now()

        record.last_error = None

        result = record.status

        db.session.commit()

        return result

    except Exception as exc:

        db.session.rollback()

        logger.exception(
            'Webhook recovery failed for %s.',
            event_id
        )

        try:

            record = lock_event(event_id)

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

            logger.exception(
                'Unable to record webhook recovery failure.'
            )

        return 'failed'

    finally:

        clear_billing_event_context()

        db.session.remove()


def reconcile_failed_webhooks():

    results = {

        'checked': 0,

        'processed': 0,

        'ignored': 0,

        'skipped': 0,

        'failed': 0

    }

    cutoff = now() - timedelta(
        minutes=WEBHOOK_RETRY_DELAY
    )

    event_ids = [

        row[0]

        for row in db.session.query(

            BillingWebhookEvent.stripe_event_id

        ).filter(

            BillingWebhookEvent.status.in_((
                'pending',
                'failed',
                'processing'
            )),

            BillingWebhookEvent.event_type.in_(
                RETRYABLE_WEBHOOK_TYPES
            ),

            BillingWebhookEvent.attempts
                < MAX_WEBHOOK_ATTEMPTS,

            BillingWebhookEvent.received <= cutoff,

            or_(

                BillingWebhookEvent.last_attempt.is_(None),

                BillingWebhookEvent.last_attempt <= cutoff

            )

        ).order_by(

            BillingWebhookEvent.last_attempt.asc().nullsfirst(),

            BillingWebhookEvent.received.asc()

        ).limit(

            WEBHOOK_BATCH_SIZE

        ).all()

    ]

    db.session.rollback()

    for event_id in event_ids:

        results['checked'] += 1

        status = reconcile_webhook_event(
            event_id
        )

        if status in results:

            results[status] += 1

    return results


# =========================================================
# SUBSCRIPTION RECONCILIATION
# =========================================================
def verify_unchanged_subscription(subscription_id):

    subscription = BillingSubscription.query.filter_by(
        stripe_subscription_id=subscription_id
    ).first()

    if not subscription:
        db.session.rollback()
        return False

    if subscription.status != 'active':
        db.session.rollback()
        return False

    if subscription.cancel_at_period_end:
        db.session.rollback()
        return False

    if subscription.payment_failed_at or subscription.grace_until:
        db.session.rollback()
        return False

    items = BillingSubscriptionItem.query.filter_by(
        subscription_id=subscription.id,
        active=True
    ).all()

    if len(items) != 1:
        db.session.rollback()
        return False

    item = items[0]

    account = db.session.get(
        BillingAccount,
        subscription.billing_account_id
    )

    price = db.session.get(
        BillingPrice,
        item.billing_price_id
    )

    license = db.session.get(
        License,
        item.license_id
    )

    if not all((account, price, license)):
        db.session.rollback()
        return False

    if license.source != 'stripe':
        db.session.rollback()
        return False

    if license.kind != 'subscription':
        db.session.rollback()
        return False

    if license.product != price.product:
        db.session.rollback()
        return False

    if license.customer_id != account.customer_id:
        db.session.rollback()
        return False

    if license.company_id != account.company_id:
        db.session.rollback()
        return False

    if license.seat_count != item.quantity:
        db.session.rollback()
        return False

    if not item.paid_through:
        db.session.rollback()
        return False

    if item.paid_through <= now():
        db.session.rollback()
        return False

    if not item.current_period_end:
        db.session.rollback()
        return False

    if item.paid_through < item.current_period_end:
        db.session.rollback()
        return False

    if license.expires != item.paid_through:
        db.session.rollback()
        return False

    if not subscription.last_invoice_id:
        db.session.rollback()
        return False

    pending = BillingSeatChange.query.filter(

        BillingSeatChange.subscription_item_id == item.id,

        BillingSeatChange.status.in_((
            'pending',
            'processing',
            'awaiting_payment',
            'requires_review'
        ))

    ).first()

    if pending:
        db.session.rollback()
        return False

    # Capture the database state before making
    # the network request.

    previous_sync = subscription.last_synced

    local_subscription_id = subscription.id

    expected_customer = account.stripe_customer_id

    expected_item = item.stripe_item_id

    expected_price = price.stripe_price_id

    expected_quantity = item.quantity

    expected_invoice = subscription.last_invoice_id

    expected_period_end = int(
        item.current_period_end.replace(
            tzinfo=timezone.utc
        ).timestamp()
    )

    expected_period_start = (

        int(
            item.current_period_start.replace(
                tzinfo=timezone.utc
            ).timestamp()
        )

        if item.current_period_start
        else None

    )

    db.session.rollback()

    # Only one Stripe request on the healthy path.
    # Expand the invoice so its payment status can
    # be checked without a separate API request.

    remote = stripe_dict(

        stripe_client().v1.subscriptions.retrieve(

            subscription_id,

            params={
                'expand': ['latest_invoice']
            }

        )

    )

    if remote.get('id') != subscription_id:
        return False

    if remote.get('livemode') != stripe_live_mode():
        return False

    if stripe_id(remote.get('customer')) != expected_customer:
        return False

    if remote.get('status') != 'active':
        return False

    if remote.get('cancel_at_period_end'):
        return False

    if remote.get('cancel_at'):
        return False

    if remote.get('pending_update'):
        return False

    if remote.get('pause_collection'):
        return False

    if remote.get('schedule'):
        return False

    remote_invoice = remote.get('latest_invoice')

    if not isinstance(remote_invoice, dict):
        return False

    if remote_invoice.get('id') != expected_invoice:
        return False

    if remote_invoice.get('status') != 'paid':
        return False

    if (
        stripe_id(remote_invoice.get('customer'))
        != expected_customer
    ):
        return False

    if (
        invoice_subscription_id(remote_invoice)
        != subscription_id
    ):
        return False

    remote_items = remote.get('items') or {}

    if remote_items.get('has_more'):
        return False

    remote_items = remote_items.get('data') or []

    if len(remote_items) != 1:
        return False

    remote_item = remote_items[0]

    if remote_item.get('id') != expected_item:
        return False

    if stripe_id(remote_item.get('price')) != expected_price:
        return False

    if remote_item.get('quantity') != expected_quantity:
        return False

    if (
        remote_item.get('current_period_end')
        != expected_period_end
    ):
        return False

    if (
        remote_item.get('current_period_start')
        != expected_period_start
    ):
        return False

    # Make sure no webhook changed the local
    # subscription while Stripe was being queried.

    current = BillingSubscription.query.filter_by(
        id=local_subscription_id
    ).populate_existing().with_for_update().first()

    if not current:
        db.session.rollback()
        return False

    if current.last_synced != previous_sync:
        db.session.rollback()
        return False

    if current.status != 'active':
        db.session.rollback()
        return False

    if current.last_invoice_id != expected_invoice:
        db.session.rollback()
        return False

    current.last_synced = now()

    db.session.commit()

    return True



def reconcile_subscription(subscription_id):

    clear_billing_event_context()

    g.stripe_billing_event_type = (
        'automatic subscription reconciliation'
    )

    try:

        # =================================================
        # FAST PATH - HEALTHY, UNCHANGED SUBSCRIPTIONS
        # =================================================

        if verify_unchanged_subscription(subscription_id):

            return 'unchanged'

        # =================================================
        # FULL SUBSCRIPTION RECONCILIATION
        # =================================================

        context = synchronize_subscription(
            subscription_id
        )

        if not context:

            db.session.rollback()

            return 'skipped'

        subscription = context['subscription']

        account = context['account']

        price = context['price']

        item = context['item']

        remote = context['remote']

        if remote.get('livemode') != stripe_live_mode():

            raise ValueError(
                'Subscription environment mismatch.'
            )

        latest_invoice_id = stripe_id(

            remote.get('latest_invoice')

        )

        # Synchronize subscription status and existing
        # license access before recovering invoice events.

        update_license_access(context)

        db.session.commit()

        if not latest_invoice_id:

            return 'synchronized'

        invoice = stripe_dict(

            stripe_client().v1.invoices.retrieve(
                latest_invoice_id
            )

        )

        if invoice.get('id') != latest_invoice_id:

            raise ValueError(
                'Subscription invoice ID mismatch.'
            )

        if stripe_id(

            invoice.get('customer')

        ) != account.stripe_customer_id:

            raise ValueError(
                'Subscription invoice customer mismatch.'
            )

        if invoice_subscription_id(

            invoice

        ) != subscription_id:

            raise ValueError(
                'Invoice subscription mismatch.'
            )

        if invoice.get('currency') != price.currency:

            raise ValueError(
                'Subscription invoice currency mismatch.'
            )

        if invoice.get('livemode') != stripe_live_mode():

            raise ValueError(
                'Invoice environment mismatch.'
            )

        invoice_status = invoice.get('status')

        billing_reason = invoice.get('billing_reason')

        # Release the read transaction before the
        # existing webhook handlers acquire their locks.

        db.session.rollback()

        # =================================================
        # RECOVER SUCCESSFUL PAYMENTS
        # =================================================

        if invoice_status == 'paid':

            handle_invoice_paid({

                'id': latest_invoice_id

            })

            db.session.commit()

            return 'payment_verified'

        # =================================================
        # RECOVER FAILED PAYMENTS
        # =================================================

        # An open invoice alone does not establish that
        # a payment attempt has failed. Recover failure
        # timestamps through actual Stripe webhook events.

        # Seat adjustment invoices must never be treated
        # as failed recurring subscription renewals.

        if billing_reason == 'subscription_update':

            return 'synchronized'

        return 'synchronized'

    except Exception:

        db.session.rollback()

        logger.exception(

            'Subscription reconciliation failed for %s.',

            subscription_id

        )

        return 'failed'

    finally:

        clear_billing_event_context()

        db.session.remove()

def reconcile_subscriptions():

    results = {

        'checked': 0,

        'unchanged': 0,

        'synchronized': 0,

        'payment_verified': 0,

        'skipped': 0,

        'failed': 0

    }

    cutoff = now() - timedelta(

        seconds=reconciliation_interval()

    )

    subscription_ids = [

        row[0]

        for row in db.session.query(

            BillingSubscription.stripe_subscription_id

        ).filter(

            BillingSubscription.status.in_((

                'active',

                'trialing',

                'past_due',

                'unpaid',

                'incomplete',

                'paused'

            )),

            or_(

                BillingSubscription.last_synced.is_(None),

                BillingSubscription.last_synced <= cutoff

            )

        ).order_by(

            BillingSubscription.last_synced.asc().nullsfirst(),

            BillingSubscription.id.asc()

        ).limit(

            SUBSCRIPTION_BATCH_SIZE

        ).all()

    ]

    db.session.rollback()

    for subscription_id in subscription_ids:

        results['checked'] += 1

        status = reconcile_subscription(

            subscription_id

        )

        if status in results:

            results[status] += 1

    return results
