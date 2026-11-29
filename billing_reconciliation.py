
import logging

from datetime import timedelta

from flask import g

from sqlalchemy import or_

from management import db

from billing import (
    BillingSubscription,
    BillingWebhookEvent,
    stripe_client,
    reconciliation_interval,
    now
)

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

    'invoice.payment_failed'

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

def reconcile_subscription(subscription_id):

    clear_billing_event_context()

    g.stripe_billing_event_type = (
        'automatic subscription reconciliation'
    )

    try:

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
