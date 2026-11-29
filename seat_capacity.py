from billing import (
    BillingSubscriptionItem,
    BillingSeatChange
)


ACTIVE_REDUCTION_STATUSES = (
    'pending',
    'processing',
    'awaiting_payment',
    'requires_review'
)


def effective_seat_capacity(license):

    capacity = license.seat_count

    if license.source != 'stripe':
        return capacity

    item = BillingSubscriptionItem.query.filter_by(
        license_id=license.id
    ).first()

    if not item:
        return capacity

    reduction = BillingSeatChange.query.filter(

        BillingSeatChange.subscription_item_id == item.id,

        BillingSeatChange.direction == 'decrease',

        BillingSeatChange.status.in_(
            ACTIVE_REDUCTION_STATUSES
        )

    ).first()

    if reduction:

        capacity = min(
            capacity,
            reduction.requested_quantity
        )

    return capacity