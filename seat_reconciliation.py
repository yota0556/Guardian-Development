
import stripe

from datetime import timedelta
from flask import current_app
from seat_recovery import recover_missing_seat_invoice

from management import db

from billing import (
    BillingAccount,
    BillingSubscription,
    BillingSubscriptionItem,
    BillingSeatChange,
    stripe_client,
    now
)

from billing_webhooks import (
    stripe_dict,
    stripe_id,
    invoice_subscription_id,
    synchronize_subscription,
    update_license_access
)


# =========================================================
# RECONCILE INDIVIDUAL SEAT ADJUSTMENT
# =========================================================

def reconcile_seat_change(change_id):

    change = db.session.get(
        BillingSeatChange,
        change_id
    )

    if not change:
        return 'missing'

    if change.status not in (
        'processing',
        'awaiting_payment',
        'requires_review'
    ):
        return change.status

    item = db.session.get(
        BillingSubscriptionItem,
        change.subscription_item_id
    )

    if not item:
        raise ValueError(
            'Seat adjustment subscription item is missing.'
        )

    subscription = db.session.get(
        BillingSubscription,
        item.subscription_id
    )

    account = db.session.get(
        BillingAccount,
        subscription.billing_account_id
    )

    client = stripe_client()

    remote = stripe_dict(
        client.v1.subscriptions.retrieve(
            subscription.stripe_subscription_id
        )
    )

    if stripe_id(remote.get('customer')) != account.stripe_customer_id:
        raise ValueError(
            'Stripe customer mismatch during reconciliation.'
        )

    remote_items = (
        remote.get('items') or {}
    ).get('data') or []

    if len(remote_items) != 1:
        raise ValueError(
            'Unexpected Stripe subscription item count.'
        )

    remote_item = remote_items[0]

    if remote_item.get('id') != item.stripe_item_id:
        raise ValueError(
            'Stripe subscription item mismatch.'
        )

    remote_quantity = remote_item.get('quantity')

    pending_update = remote.get('pending_update')

    # -------------------------------------------------
    # RECOVER CONFIRMED SEAT REDUCTIONS
    # -------------------------------------------------

    if change.direction == 'decrease':

        if (
            remote_quantity == change.requested_quantity
            and not pending_update
        ):

            context = synchronize_subscription(
                subscription.stripe_subscription_id
            )

            if not context:
                raise ValueError(
                    'Unable to synchronize seat reduction.'
                )

            update_license_access(context)

            db.session.commit()

            return 'completed'

        return 'requires_review'

    # -------------------------------------------------
    # RECOVER SEAT INCREASES
    # -------------------------------------------------

    if change.direction != 'increase':
        raise ValueError(
            'Unsupported seat adjustment direction.'
        )

    if not change.stripe_invoice_id:

        recovered = recover_missing_seat_invoice(
            change,
            item,
            subscription,
            account
        )

        if not recovered:
            return 'requires_review'

        change = db.session.get(
            BillingSeatChange,
            change_id
        )

        if not change:
            return 'missing'

        if change.status not in (
            'processing',
            'awaiting_payment',
            'requires_review'
        ):
            return change.status

        if not change.stripe_invoice_id:
            return 'requires_review'

        # Refresh the current Stripe subscription.
        # Payment may have completed during recovery.

        return reconcile_seat_change(change_id)


    invoice = stripe_dict(
        client.v1.invoices.retrieve(
            change.stripe_invoice_id
        )
    )

    if stripe_id(invoice.get('customer')) != account.stripe_customer_id:
        raise ValueError(
            'Adjustment invoice customer mismatch.'
        )

    if invoice_subscription_id(invoice) != subscription.stripe_subscription_id:
        raise ValueError(
            'Adjustment invoice subscription mismatch.'
        )

    if invoice.get('currency') != change.currency:
        raise ValueError(
            'Adjustment invoice currency mismatch.'
        )

    if invoice.get('billing_reason') != 'subscription_update':
        raise ValueError(
            'Unexpected adjustment invoice type.'
        )

    invoice_status = invoice.get('status')

    # -------------------------------------------------
    # SUCCESSFUL PAYMENT
    # -------------------------------------------------

    if (
        invoice_status == 'paid'
        and remote_quantity == change.requested_quantity
        and not pending_update
    ):

        context = synchronize_subscription(
            subscription.stripe_subscription_id
        )

        if not context:
            raise ValueError(
                'Unable to synchronize seat increase.'
            )

        update_license_access(context)

        db.session.commit()

        return 'completed'

    # -------------------------------------------------
    # EXPIRED ADJUSTMENT
    # -------------------------------------------------

    if (
        invoice_status == 'void'
        and not pending_update
        and remote_quantity == change.previous_quantity
    ):

        change = BillingSeatChange.query.filter_by(
            id=change_id
        ).populate_existing().with_for_update().first()

        if change.status not in (
            'processing',
            'awaiting_payment',
            'requires_review'
        ):
            return change.status

        change.status = 'expired'
        change.completed = now()

        change.last_error = (
            'The Stripe seat adjustment expired. '
            'The original seat quantity remains unchanged.'
        )

        db.session.commit()

        return 'expired'

    # -------------------------------------------------
    # PAYMENT STILL PENDING
    # -------------------------------------------------

    if (
        invoice_status == 'open'
        and pending_update
        and remote_quantity == change.previous_quantity
    ):

        return 'awaiting_payment'

    return 'requires_review'


# =========================================================
# RECONCILE ALL UNRESOLVED ADJUSTMENTS
# =========================================================

def persist_reconciliation_status(change_id, status):

    if status not in (
        'requires_review',
        'awaiting_payment'
    ):

        return status

    change = BillingSeatChange.query.filter_by(
        id=change_id
    ).populate_existing().with_for_update().first()

    if not change:

        db.session.rollback()

        return 'missing'

    if change.status not in (
        'processing',
        'awaiting_payment',
        'requires_review'
    ):

        current_status = change.status

        db.session.rollback()

        return current_status

    if change.status != status:

        change.status = status

        if status == 'requires_review':

            change.last_error = (
                'Automatic reconciliation could not '
                'safely confirm the adjustment. '
                'Further review is required.'
            )

        elif status == 'awaiting_payment':

            change.last_error = None

    db.session.commit()

    return status

def reconcile_pending_seat_changes():

    results = {
        'checked': 0,
        'completed': 0,
        'expired': 0,
        'awaiting_payment': 0,
        'requires_review': 0,
        'errors': 0
    }

    cutoff = now() - timedelta(minutes=5)

    change_ids = [

        row[0]

        for row in db.session.query(
            BillingSeatChange.id
        ).filter(

            BillingSeatChange.status.in_((
                'processing',
                'awaiting_payment',
                'requires_review'
            )),

            BillingSeatChange.updated <= cutoff

        ).order_by(

            BillingSeatChange.updated.asc()

        ).all()

    ]

    db.session.rollback()

    for change_id in change_ids:

        results['checked'] += 1

        try:

            status = reconcile_seat_change(
                change_id
            )

            db.session.rollback()

            status = persist_reconciliation_status(
                change_id,
                status
            )

            if status in results:

                results[status] += 1

        except Exception:

            db.session.rollback()

            results['errors'] += 1

            current_app.logger.exception(
                'Seat reconciliation failed '
                'for adjustment %s.',
                change_id
            )

        finally:

            db.session.remove()

    return results


def register_seat_reconciliation_commands(app):

    @app.cli.command('reconcile-seats')
    def reconcile_seats_command():

        results = reconcile_pending_seat_changes()

        print('\nGuardian Seat Reconciliation')
        print('----------------------------')

        for key, value in results.items():

            label = key.replace('_', ' ').title()

            print(f'{label}: {value}')

        print()
