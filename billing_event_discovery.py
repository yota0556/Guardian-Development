
import logging

from datetime import timedelta, timezone

from sqlalchemy.dialects.postgresql import insert

from management import db

from billing import (
    BillingEventCheckpoint,
    BillingWebhookEvent,
    stripe_client,
    now
)

from billing_webhooks import (
    stripe_dict,
    stripe_datetime,
    stripe_live_mode
)


logger = logging.getLogger(
    'guardian.billing.discovery'
)


# =========================================================
# DISCOVERY CONFIGURATION
# =========================================================

INITIAL_LOOKBACK_DAYS = 7

OVERLAP_SECONDS = 300

SETTLEMENT_DELAY_SECONDS = 60

MAX_SCAN_WINDOW_HOURS = 24


DISCOVERY_EVENT_TYPES = (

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
# CHECKPOINT MANAGEMENT
# =========================================================

def checkpoint_name():

    environment = (
        'live'
        if stripe_live_mode()
        else 'test'
    )

    return f'stripe-events-{environment}'


def get_discovery_checkpoint():

    name = checkpoint_name()

    statement = insert(

        BillingEventCheckpoint.__table__

    ).values(

        name=name,

        last_scanned_at=now() - timedelta(
            days=INITIAL_LOOKBACK_DAYS
        )

    ).on_conflict_do_nothing(

        index_elements=['name']

    )

    db.session.execute(statement)

    db.session.commit()

    return BillingEventCheckpoint.query.filter_by(

        name=name

    ).one()


def unix_timestamp(value):

    return int(

        value.replace(

            tzinfo=timezone.utc

        ).timestamp()

    )


# =========================================================
# DISCOVERED EVENT REGISTRATION
# =========================================================

def register_discovered_event(event):

    if event.get('livemode') != stripe_live_mode():

        raise ValueError(
            'Discovered event environment mismatch.'
        )

    if event.get('type') not in DISCOVERY_EVENT_TYPES:

        raise ValueError(
            'Unexpected discovered event type.'
        )

    event_id = event.get('id')

    if not event_id:

        raise ValueError(
            'Discovered Stripe event has no ID.'
        )

    event_object = (

        event.get('data') or {}

    ).get('object') or {}

    statement = insert(

        BillingWebhookEvent.__table__

    ).values(

        stripe_event_id=event_id,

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

    ).returning(

        BillingWebhookEvent.id

    )

    inserted_id = db.session.execute(

        statement

    ).scalar_one_or_none()

    db.session.commit()

    return inserted_id is not None


# =========================================================
# STRIPE EVENT DISCOVERY
# =========================================================

def discover_missed_webhooks():

    results = {

        'checked': 0,

        'discovered': 0,

        'duplicates': 0,

        'errors': 0,

        'catching_up': False,

        'scanned_through': None

    }

    checkpoint_id = None

    try:

        checkpoint = get_discovery_checkpoint()

        checkpoint_id = checkpoint.id

        previous_checkpoint = (
            checkpoint.last_scanned_at
        )

        settled_time = now() - timedelta(

            seconds=SETTLEMENT_DELAY_SECONDS

        )

        # Stripe's Events API has a limited
        # historical retention period.
        #
        # Do not silently skip an unrecoverable gap.

        if previous_checkpoint < now() - timedelta(days=29):

            raise RuntimeError(

                'Stripe event checkpoint is too old. '

                'Manual billing reconciliation is required.'

            )

        if previous_checkpoint >= settled_time:

            results['scanned_through'] = (
                previous_checkpoint.isoformat()
                + 'Z'
            )

            db.session.rollback()

            return results

        scan_start = previous_checkpoint - timedelta(

            seconds=OVERLAP_SECONDS

        )

        scan_end = min(

            settled_time,

            previous_checkpoint + timedelta(

                hours=MAX_SCAN_WINDOW_HOURS

            )

        )

        results['catching_up'] = (
            scan_end < settled_time
        )

        # Release the database transaction before
        # communicating with Stripe.

        db.session.rollback()

        client = stripe_client()

        events = client.v1.events.list(

            params={

                'types': list(
                    DISCOVERY_EVENT_TYPES
                ),

                'created': {

                    'gte': unix_timestamp(
                        scan_start
                    ),

                    'lte': unix_timestamp(
                        scan_end
                    )

                },

                'limit': 100

            }

        )

        for raw_event in events.auto_paging_iter():

            event = stripe_dict(raw_event)

            results['checked'] += 1

            inserted = register_discovered_event(

                event

            )

            if inserted:

                results['discovered'] += 1

            else:

                results['duplicates'] += 1

        # Only advance the checkpoint after every
        # page has been successfully retrieved
        # and every event has been registered.

        checkpoint = BillingEventCheckpoint.query.filter_by(

            id=checkpoint_id

        ).populate_existing().with_for_update().one()

        if checkpoint.last_scanned_at != previous_checkpoint:

            raise RuntimeError(
                'Discovery checkpoint changed during scan.'
            )

        checkpoint.last_scanned_at = scan_end

        checkpoint.last_success_at = now()

        checkpoint.last_error = None

        db.session.commit()

        results['scanned_through'] = (
            scan_end.isoformat() + 'Z'
        )

        return results

    except Exception as exc:

        db.session.rollback()

        results['errors'] += 1

        logger.exception(

            'Stripe event discovery failed.'

        )

        if checkpoint_id is not None:

            try:

                checkpoint = (
                    BillingEventCheckpoint.query.filter_by(

                        id=checkpoint_id

                    ).with_for_update().first()
                )

                if checkpoint:

                    checkpoint.last_error = (

                        type(exc).__name__

                        + ': '

                        + str(exc)[:1500]

                    )

                    db.session.commit()

            except Exception:

                db.session.rollback()

                logger.exception(

                    'Unable to save discovery error.'

                )

        return results

    finally:

        db.session.remove()
