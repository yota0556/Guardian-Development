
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

import time
import stripe

from flask import (
    request,
    jsonify,
    current_app
)

from management import limiter
from accounts import accounts
from billing import stripe_client

from billing_webhooks import (
    stripe_dict,
    stripe_id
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


# =========================================================
# STRIPE SUBSCRIPTION VALIDATION
# =========================================================

def verify_remote_seat_subscription(context):

    account = context['account']

    company = context['company']

    subscription = context['subscription']

    item = context['item']

    price = context['price']

    client = stripe_client()

    remote = stripe_dict(
        client.v1.subscriptions.retrieve(
            subscription.stripe_subscription_id
        )
    )

    if remote.get('id') != subscription.stripe_subscription_id:

        raise SeatChangeError(
            'Stripe subscription verification failed.'
        )

    if stripe_id(remote.get('customer')) != account.stripe_customer_id:

        raise SeatChangeError(
            'Stripe customer ownership could not be verified.'
        )

    metadata = remote.get('metadata') or {}

    if (

        metadata.get('guardian_account_type') != 'company'

        or metadata.get('guardian_company_id') != str(company.id)

        or metadata.get('guardian_billing_account_id') != str(account.id)

    ):

        raise SeatChangeError(
            'Stripe company ownership could not be verified.'
        )

    if remote.get('status') != 'active':

        raise SeatChangeError(
            'The Stripe subscription is not active.'
        )

    if (

        remote.get('cancel_at_period_end')

        or remote.get('cancel_at')

    ):

        raise SeatChangeError(
            'This subscription is scheduled for cancellation.'
        )

    if remote.get('pending_update'):

        raise SeatChangeError(
            'Stripe is already processing a subscription change.'
        )

    if remote.get('schedule'):

        raise SeatChangeError(
            'This subscription has a scheduled modification.'
        )

    if remote.get('collection_method') != 'charge_automatically':

        raise SeatChangeError(
            'This subscription does not support automatic seat changes.'
        )

    if remote.get('pause_collection'):

        raise SeatChangeError(
            'Payment collection is currently paused.'
        )

    items = remote.get('items') or {}

    remote_items = items.get('data') or []

    if len(remote_items) != 1 or items.get('has_more'):

        raise SeatChangeError(
            'Subscriptions with multiple items are not supported.'
        )

    remote_item = remote_items[0]

    if remote_item.get('id') != item.stripe_item_id:

        raise SeatChangeError(
            'The Stripe subscription item does not match.'
        )

    if stripe_id(remote_item.get('price')) != price.stripe_price_id:

        raise SeatChangeError(
            'The Stripe subscription price does not match.'
        )

    if remote_item.get('quantity') != item.quantity:

        raise SeatChangeError(
            'Stripe and Guardian seat quantities do not match. '
            'Please contact support.'
        )

    latest_invoice_id = stripe_id(
        remote.get('latest_invoice')
    )

    if not latest_invoice_id:

        raise SeatChangeError(
            'The subscription payment could not be verified.'
        )

    latest_invoice = stripe_dict(
        client.v1.invoices.retrieve(
            latest_invoice_id
        )
    )

    if latest_invoice.get('status') != 'paid':

        raise SeatChangeError(
            'The latest subscription invoice has not been paid.'
        )

    return remote


# =========================================================
# STRIPE SEAT CHANGE PREVIEW
# =========================================================

SEAT_PREVIEW_VALID_SECONDS = 300


def preview_seat_change(
    context,
    requested_quantity
):

    summary = build_seat_change_summary(

        context,

        requested_quantity

    )

    remote = verify_remote_seat_subscription(
        context
    )

    subscription = context['subscription']

    account = context['account']

    item = context['item']

    price = context['price']

    proration_date = int(time.time())

    remote_item = remote['items']['data'][0]

    summary.update({

        'proration_date': proration_date,

        'preview_expires_at': (

            proration_date
            + SEAT_PREVIEW_VALID_SECONDS

        ),

        'current_period_end': (

            remote_item.get('current_period_end')
            or remote.get('current_period_end')

        ),

        'immediate_subtotal': 0,

        'immediate_tax': 0,

        'immediate_amount': 0,

        'requires_payment': False,

        'preview_source': 'guardian',

        'recurring_amount_is_base_price': True

    })

    # Seat reductions never create prorated credits.
    # No Stripe invoice preview is necessary.

    if summary['direction'] == 'decrease':

        summary['requires_payment_preview'] = False

        return summary

    # Seat increases use Stripe's actual proration engine.

    client = stripe_client()

    preview = stripe_dict(

        client.v1.invoices.create_preview(

            params={

                'customer': account.stripe_customer_id,

                'subscription': (
                    subscription.stripe_subscription_id
                ),

                'preview_mode': 'next',

                'subscription_details': {

                    'items': [

                        {

                            'id': item.stripe_item_id,

                            'quantity': (
                                summary['requested_quantity']
                            )

                        }

                    ],

                    'proration_behavior': 'always_invoice',

                    'proration_date': proration_date

                }

            }

        )

    )

    currency = (
        preview.get('currency') or ''
    ).lower()

    if currency != price.currency.lower():

        raise SeatChangeError(
            'Stripe returned an unexpected invoice currency.'
        )

    if stripe_id(preview.get('customer')) != account.stripe_customer_id:

        raise SeatChangeError(
            'Stripe returned an unexpected invoice customer.'
        )

    amount_due = preview.get('amount_due')

    subtotal = preview.get('subtotal')

    total = preview.get('total')

    if (

        not isinstance(amount_due, int)

        or not isinstance(subtotal, int)

        or not isinstance(total, int)

        or amount_due < 0

    ):

        raise SeatChangeError(
            'Stripe returned an invalid invoice amount.'
        )

    # Stripe's invoice amount_due is authoritative.
    # Existing customer credits may reduce the amount due.

    tax_amount = sum(

        int(tax.get('amount') or 0)

        for tax in (
            preview.get('total_taxes') or []
        )

    )

    summary.update({

        'immediate_subtotal': subtotal,

        'immediate_tax': tax_amount,

        'immediate_total': total,

        'immediate_amount': amount_due,

        'requires_payment': amount_due > 0,

        'requires_payment_preview': False,

        'preview_source': 'stripe',

        'stripe_preview_id': preview.get('id')

    })

    return summary


# =========================================================
# COMPANY SEAT PREVIEW ENDPOINT
# =========================================================

@accounts.get(
    '/company/billing/seats/<int:item_id>/preview'
)
@limiter.limit('20 per minute')
def company_seat_preview(item_id):

    try:

        context = get_seat_change_context(

            item_id,

            lock=False

        )

        requested_quantity = request.args.get(
            'quantity'
        )

        summary = preview_seat_change(

            context,

            requested_quantity

        )

        response = jsonify({

            'success': True,

            'preview': summary

        })

        response.headers['Cache-Control'] = 'no-store'

        return response

    except SeatChangeError as exc:

        response = jsonify({

            'success': False,

            'error': str(exc)

        })

        response.headers['Cache-Control'] = 'no-store'

        return response, 400

    except stripe.StripeError:

        current_app.logger.exception(
            'Stripe company seat preview failed.'
        )

        response = jsonify({

            'success': False,

            'error': (
                'Unable to calculate the seat adjustment price. '
                'Please try again shortly.'
            )

        })

        response.headers['Cache-Control'] = 'no-store'

        return response, 502

def seat_execution_enabled():

    return (

        seat_changes_enabled()

        and os.getenv(
            'GUARDIAN_SEAT_EXECUTION_ENABLED',
            'false'
        ).strip().lower() in (
            'true',
            '1',
            'yes'
        )

    )