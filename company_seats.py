
"""Guardian Development company seat management."""

import os

from flask import abort

from management import db

from billing import (
    BillingAccount,
    BillingPrice,
    BillingSubscription,
    BillingSubscriptionItem,
    BillingSeatChange,
    billing_enabled,
    now
)

from licensing import (
    License,
    Assignment
)

from company_billing import (
    require_company_billing,
    is_internal_company
)


# =========================================================
# CONFIGURATION
# =========================================================

def seat_changes_enabled():

    return os.getenv(
        'GUARDIAN_SEAT_CHANGES_ENABLED',
        'false'
    ).strip().lower() in (
        'true',
        '1',
        'yes'
    )


ACTIVE_SEAT_CHANGE_STATUSES = (

    'pending',

    'processing',

    'awaiting_payment',

    'requires_review'

)


# =========================================================
# EXCEPTIONS
# =========================================================

class SeatChangeError(Exception):

    pass


# =========================================================
# AUTHORIZATION
# =========================================================

def can_manage_seats(company):

    if not seat_changes_enabled():

        return False

    return (
        billing_enabled()
        or is_internal_company(company)
    )


# =========================================================
# SUBSCRIPTION CONTEXT
# =========================================================

def get_seat_change_context(
    item_id,
    lock=False
):

    actor, company = require_company_billing(
        lock=lock
    )

    if not can_manage_seats(company):

        abort(403)

    account_query = BillingAccount.query.filter_by(

        company_id=company.id,

        customer_id=None

    ).populate_existing()

    if lock:

        account_query = account_query.with_for_update()

    account = account_query.first()

    if not account:

        abort(404)

    if not account.stripe_customer_id:

        raise SeatChangeError(
            'The company does not have a Stripe billing account.'
        )

    item_query = (

        BillingSubscriptionItem.query

        .join(
            BillingSubscription,
            BillingSubscription.id
            == BillingSubscriptionItem.subscription_id
        )

        .filter(

            BillingSubscriptionItem.id == item_id,

            BillingSubscription.billing_account_id
            == account.id

        )

        .populate_existing()

    )

    if lock:

        item_query = item_query.with_for_update(
            of=BillingSubscriptionItem
        )

    item = item_query.first()

    if not item:

        abort(404)

    subscription_query = BillingSubscription.query.filter_by(

        id=item.subscription_id,

        billing_account_id=account.id

    ).populate_existing()

    if lock:

        subscription_query = (
            subscription_query.with_for_update()
        )

    subscription = subscription_query.first()

    if not subscription:

        abort(404)

    price = db.session.get(
        BillingPrice,
        item.billing_price_id
    )

    if not price:

        raise SeatChangeError(
            'The subscription pricing record is missing.'
        )

    if not item.license_id:

        raise SeatChangeError(
            'The subscription does not have an issued license.'
        )

    license_query = License.query.filter_by(

        id=item.license_id,

        company_id=company.id,

        customer_id=None

    ).populate_existing()

    if lock:

        license_query = license_query.with_for_update()

    license = license_query.first()

    if not license:

        raise SeatChangeError(
            'The subscription license could not be verified.'
        )

    assigned_count = Assignment.query.filter_by(

        license_id=license.id

    ).count()

    pending_change = BillingSeatChange.query.filter(

        BillingSeatChange.subscription_item_id == item.id,

        BillingSeatChange.status.in_(
            ACTIVE_SEAT_CHANGE_STATUSES
        )

    ).first()

    return {

        'actor': actor,

        'company': company,

        'account': account,

        'subscription': subscription,

        'item': item,

        'price': price,

        'license': license,

        'assigned_count': assigned_count,

        'pending_change': pending_change

    }


# =========================================================
# SUBSCRIPTION VALIDATION
# =========================================================

def validate_seat_subscription(context):

    subscription = context['subscription']

    item = context['item']

    price = context['price']

    license = context['license']

    if subscription.status != 'active':

        raise SeatChangeError(
            'Only active subscriptions can change seat quantities.'
        )

    if (
        subscription.cancel_at_period_end
        or subscription.cancel_at
    ):

        raise SeatChangeError(
            'A subscription scheduled for cancellation '
            'cannot change seat quantities.'
        )

    if not item.active:

        raise SeatChangeError(
            'This subscription item is inactive.'
        )

    if not subscription.stripe_subscription_id:

        raise SeatChangeError(
            'The Stripe subscription reference is missing.'
        )

    if not item.stripe_item_id:

        raise SeatChangeError(
            'The Stripe subscription item reference is missing.'
        )

    if not price.stripe_price_id:

        raise SeatChangeError(
            'The Stripe price reference is missing.'
        )

    if price.billing_type != 'subscription':

        raise SeatChangeError(
            'This product is not a subscription.'
        )

    if price.audience not in (
        'company',
        'both'
    ):

        raise SeatChangeError(
            'This pricing plan does not support companies.'
        )

    if not price.seat_based:

        raise SeatChangeError(
            'This subscription does not support seat adjustments.'
        )

    if not license.active:

        raise SeatChangeError(
            'The associated license is not active.'
        )

    if (
        license.source != 'stripe'
        or license.kind != 'subscription'
    ):

        raise SeatChangeError(
            'This license is not managed by Stripe subscriptions.'
        )

    if license.product != price.product:

        raise SeatChangeError(
            'The subscription and license products do not match.'
        )

    if item.quantity != license.seat_count:

        raise SeatChangeError(
            'The subscription and license seat quantities '
            'do not match. Please contact support.'
        )

    if not item.paid_through or item.paid_through <= now():

        raise SeatChangeError(
            'The subscription does not have a current paid period.'
        )

    if context['assigned_count'] > item.quantity:

        raise SeatChangeError(
            'The subscription has more assigned employees '
            'than purchased seats.'
        )

    if context['pending_change']:

        raise SeatChangeError(
            'A seat adjustment is already being processed.'
        )

    return True


# =========================================================
# QUANTITY VALIDATION
# =========================================================

def parse_seat_quantity(value):

    if isinstance(value, bool):

        raise SeatChangeError(
            'Enter a valid seat quantity.'
        )

    value = str(value).strip()

    if (
        not value
        or not value.isascii()
        or not value.isdigit()
        or len(value) > 6
    ):

        raise SeatChangeError(
            'Enter a valid seat quantity.'
        )

    quantity = int(value)

    if quantity < 1 or quantity > 100000:

        raise SeatChangeError(
            'The requested seat quantity is invalid.'
        )

    return quantity


def validate_seat_quantity(context, requested_quantity):

    validate_seat_subscription(context)

    quantity = parse_seat_quantity(
        requested_quantity
    )

    item = context['item']

    price = context['price']

    assigned_count = context['assigned_count']

    if quantity == item.quantity:

        raise SeatChangeError(
            'The requested quantity is already your '
            'current seat quantity.'
        )

    if quantity < price.minimum_seats:

        raise SeatChangeError(
            f'This subscription requires at least '
            f'{price.minimum_seats} seats.'
        )

    if quantity > price.maximum_seats:

        raise SeatChangeError(
            f'This subscription supports a maximum of '
            f'{price.maximum_seats} seats.'
        )

    if quantity < assigned_count:

        raise SeatChangeError(
            f'{assigned_count} seats are currently assigned. '
            'Remove employee assignments before reducing '
            'your seat quantity.'
        )

    return quantity


# =========================================================
# LOCAL CHANGE SUMMARY
# =========================================================

def build_seat_change_summary(
    context,
    requested_quantity
):

    quantity = validate_seat_quantity(

        context,

        requested_quantity

    )

    item = context['item']

    price = context['price']

    current_quantity = item.quantity

    difference = quantity - current_quantity

    direction = (

        'increase'

        if difference > 0

        else 'decrease'

    )

    return {

        'subscription_item_id': item.id,

        'product': price.product,

        'current_quantity': current_quantity,

        'requested_quantity': quantity,

        'quantity_difference': difference,

        'direction': direction,

        'assigned_seats': context['assigned_count'],

        'current_available_seats': (

            current_quantity
            - context['assigned_count']

        ),

        'new_available_seats': (

            quantity
            - context['assigned_count']

        ),

        'minimum_seats': price.minimum_seats,

        'maximum_seats': price.maximum_seats,

        'currency': price.currency,

        'unit_amount': price.amount,

        'current_recurring_amount': (

            price.amount * current_quantity

        ),

        'new_recurring_amount': (

            price.amount * quantity

        ),

        'recurring_difference': (

            price.amount * difference

        ),

        'interval': price.interval,

        'interval_count': price.interval_count,

        'immediate_amount': (

            0 if direction == 'decrease' else None

        ),

        'requires_payment_preview': (

            direction == 'increase'

        ),

        'refund_amount': 0,

        'credit_amount': 0

    }
