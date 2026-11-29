
"""Guardian Development company seat management."""

import os

from flask import abort
from seat_invoice import verify_seat_adjustment_invoice
from billing_revenue import preview_recurring_revenue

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

import secrets

from datetime import datetime, timezone

from itsdangerous import (
    URLSafeTimedSerializer,
    BadSignature,
    SignatureExpired
)

from billing_webhooks import (
    synchronize_subscription,
    update_license_access,
    invoice_subscription_id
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

def verify_seat_subscription_invoice(context, invoice):

    account = context['account']
    subscription = context['subscription']
    item = context['item']
    price = context['price']

    if stripe_id(invoice.get('customer')) != account.stripe_customer_id:
        raise SeatChangeError(
            'Stripe invoice customer mismatch.'
        )

    if invoice_subscription_id(invoice) != subscription.stripe_subscription_id:
        raise SeatChangeError(
            'Stripe invoice subscription mismatch.'
        )

    if invoice.get('currency') != price.currency:
        raise SeatChangeError(
            'Stripe invoice currency mismatch.'
        )

    if not item.paid_through or item.paid_through <= now():
        raise SeatChangeError(
            'The subscription has no current paid billing period.'
        )

    if invoice.get('status') == 'paid':
        return

    # A voided seat adjustment does not invalidate an
    # otherwise paid subscription.

    if (
        invoice.get('status') == 'void'
        and invoice.get('billing_reason') == 'subscription_update'
    ):

        change = BillingSeatChange.query.filter_by(
            subscription_item_id=item.id,
            stripe_invoice_id=invoice['id'],
            direction='increase',
            status='expired'
        ).first()

        if (
            change
            and change.previous_quantity == item.quantity
        ):
            return

    raise SeatChangeError(
        'The latest subscription invoice has not been paid.'
    )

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

    verify_seat_subscription_invoice(
        context,
        latest_invoice
    )

    return remote

# =========================================================
# DISCOUNT-AWARE RECURRING SEAT PRICING
# =========================================================

def add_recurring_seat_pricing(context, summary):

    account = context['account']

    subscription = context['subscription']

    item = context['item']

    price = context['price']

    try:

        current = preview_recurring_revenue(

            account,

            subscription,

            item,

            price,

            quantity=item.quantity

        )

        requested = preview_recurring_revenue(

            account,

            subscription,

            item,

            price,

            quantity=summary['requested_quantity']

        )

    except ValueError as exc:

        raise SeatChangeError(

            'Unable to verify recurring subscription pricing. '
            'Please try again shortly.'

        ) from exc

    summary.update({

        'current_recurring_base_amount': (
            current['gross_amount']
        ),

        'current_recurring_discount': (
            current['discount_amount']
        ),

        'current_recurring_amount': (
            current['net_amount']
        ),

        'new_recurring_base_amount': (
            requested['gross_amount']
        ),

        'new_recurring_discount': (
            requested['discount_amount']
        ),

        'new_recurring_amount': (
            requested['net_amount']
        ),

        'recurring_difference': (

            requested['net_amount']
            - current['net_amount']

        ),

        'recurring_amount_is_base_price': False,

        'recurring_preview_source': 'stripe'

    })

    return summary

# =========================================================
# STRIPE SEAT CHANGE PREVIEW
# =========================================================

SEAT_PREVIEW_VALID_SECONDS = 300


def preview_seat_change(
    context,
    requested_quantity,
    proration_date=None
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

    if proration_date is None:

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

    # =====================================================
    # DISCOUNT-AWARE RECURRING PRICING
    # =====================================================

    summary = add_recurring_seat_pricing(

        context,

        summary

    )

    # =====================================================
    # SEAT REDUCTIONS
    # =====================================================

    # Reductions never create prorated refunds or credits.
    # The recurring preview only estimates future pricing.

    if summary['direction'] == 'decrease':

        summary['requires_payment_preview'] = False

        return summary

    # =====================================================
    # SEAT INCREASES
    # =====================================================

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

    if stripe_id(preview.get('customer')) != (
        account.stripe_customer_id
    ):

        raise SeatChangeError(

            'Stripe returned an unexpected invoice customer.'

        )

    amount_due = preview.get('amount_due')

    subtotal = preview.get('subtotal')

    total = preview.get('total')

    if (

        type(amount_due) is not int

        or type(subtotal) is not int

        or type(total) is not int

        or amount_due < 0

    ):

        raise SeatChangeError(

            'Stripe returned an invalid invoice amount.'

        )

    # Stripe's amount_due remains authoritative.
    # Discounts and account credits may reduce this to $0.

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

        summary['confirmation_token'] = create_seat_preview_token(

            context,

            summary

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


# =========================================================
# SIGNED SEAT CHANGE CONFIRMATION
# =========================================================

def seat_preview_serializer():

    return URLSafeTimedSerializer(

        current_app.config['SECRET_KEY'],

        salt='guardian-company-seat-preview-v1'

    )


def create_seat_preview_token(context, summary):

    return seat_preview_serializer().dumps({

        'nonce': secrets.token_hex(16),

        'company_id': context['company'].id,

        'actor_id': context['actor'].id,

        'subscription_item_id': context['item'].id,

        'current_quantity': summary['current_quantity'],

        'requested_quantity': summary['requested_quantity'],

        'immediate_amount': summary['immediate_amount'],

        'currency': summary['currency'],

        'proration_date': summary['proration_date']

    })


def validate_seat_preview_token(context, token):

    if not token or len(token) > 4096:

        raise SeatChangeError(
            'A valid seat adjustment preview is required.'
        )

    try:

        payload = seat_preview_serializer().loads(

            token,

            max_age=SEAT_PREVIEW_VALID_SECONDS

        )

    except SignatureExpired:

        raise SeatChangeError(
            'Your price preview has expired. '
            'Please request another preview.'
        )

    except BadSignature:

        raise SeatChangeError(
            'The seat adjustment confirmation is invalid.'
        )

    if (

        payload.get('company_id') != context['company'].id

        or payload.get('actor_id') != context['actor'].id

        or payload.get('subscription_item_id') != context['item'].id

    ):

        raise SeatChangeError(
            'The seat adjustment confirmation does not '
            'belong to this account.'
        )

    if payload.get('current_quantity') != context['item'].quantity:

        raise SeatChangeError(
            'The subscription quantity has changed. '
            'Please request another preview.'
        )

    if payload.get('currency') != context['price'].currency:

        raise SeatChangeError(
            'The subscription currency has changed.'
        )

    proration_date = payload.get('proration_date')

    if (

        not isinstance(proration_date, int)

        or proration_date > int(time.time())

        or int(time.time()) - proration_date
            > SEAT_PREVIEW_VALID_SECONDS

    ):

        raise SeatChangeError(
            'The seat adjustment preview has expired.'
        )

    amount = payload.get('immediate_amount')

    if (

        isinstance(amount, bool)

        or not isinstance(amount, int)

        or amount < 0

    ):

        raise SeatChangeError(
            'Invalid seat adjustment amount.'
        )

    validate_seat_quantity(

        context,

        payload.get('requested_quantity')

    )

    return payload


# =========================================================
# CREATE PERSISTENT SEAT ADJUSTMENT
# =========================================================


def create_pending_seat_change(context, payload):

    item = context['item']
    price = context['price']
    actor = context['actor']

    quantity = validate_seat_quantity(
        context,
        payload['requested_quantity']
    )

    direction = (
        'increase'
        if quantity > item.quantity
        else 'decrease'
    )

    if (
        direction == 'decrease'
        and payload['immediate_amount'] != 0
    ):

        raise SeatChangeError(
            'Invalid seat reduction amount.'
        )

    # ---------------------------------------------
    # CONFIRMATION TOKEN REPLAY PROTECTION
    # ---------------------------------------------

    idempotency_key = (
        f"guardian-seat-change-{payload['nonce']}"
    )

    existing = BillingSeatChange.query.filter_by(
        idempotency_key=idempotency_key
    ).first()

    if existing:

        raise SeatChangeError(
            'This adjustment confirmation has already been used. '
            'Check the existing adjustment status.'
        )

    # ---------------------------------------------
    # CREATE SEAT ADJUSTMENT RECORD
    # ---------------------------------------------

    change = BillingSeatChange(

        subscription_item_id=item.id,

        initiated_by=actor.id,

        previous_quantity=item.quantity,

        requested_quantity=quantity,

        direction=direction,

        status='processing',

        currency=price.currency,

        estimated_amount=payload['immediate_amount'],

        proration_date=datetime.fromtimestamp(
            payload['proration_date'],
            tz=timezone.utc
        ).replace(tzinfo=None),

        idempotency_key=idempotency_key

    )

    db.session.add(change)

    db.session.flush()

    return change

# =========================================================
# STRIPE SEAT MODIFICATION
# =========================================================


def submit_stripe_seat_change(
    change,
    subscription_id,
    stripe_item_id
):

    client = stripe_client()

    params = {
        'items': [
            {
                'id': stripe_item_id,
                'quantity': change.requested_quantity
            }
        ]
    }

    if change.direction == 'increase':

        params.update({

            'payment_behavior': 'pending_if_incomplete',

            'proration_behavior': 'always_invoice',

            'proration_date': int(
                change.proration_date.replace(
                    tzinfo=timezone.utc
                ).timestamp()
            )

        })

    elif change.direction == 'decrease':

        params.update({

            'proration_behavior': 'none'

        })

    else:

        raise SeatChangeError(
            'Unsupported seat adjustment direction.'
        )

    return stripe_dict(

        client.v1.subscriptions.update(

            subscription_id,

            params=params,

            options={
                'idempotency_key': change.idempotency_key
            }

        )

    )

# =========================================================
# RECORD STRIPE SEAT CHANGE RESULT
# =========================================================

def record_stripe_seat_result(change_id, remote):

    change = BillingSeatChange.query.filter_by(

        id=change_id

    ).with_for_update().first()

    if not change:

        raise SeatChangeError(
            'Seat adjustment record was not found.'
        )

    item = db.session.get(

        BillingSubscriptionItem,

        change.subscription_item_id

    )

    subscription = db.session.get(

        BillingSubscription,

        item.subscription_id

    )

    account = db.session.get(

        BillingAccount,

        subscription.billing_account_id

    )

    if remote.get('id') != subscription.stripe_subscription_id:

        raise SeatChangeError(
            'Stripe subscription reference mismatch.'
        )

    if stripe_id(remote.get('customer')) != account.stripe_customer_id:

        raise SeatChangeError(
            'Stripe customer reference mismatch.'
        )

    remote_items = (
        remote.get('items') or {}
    ).get('data') or []

    if len(remote_items) != 1:

        raise SeatChangeError(
            'Unexpected Stripe subscription item count.'
        )

    remote_item = remote_items[0]

    if remote_item.get('id') != item.stripe_item_id:

        raise SeatChangeError(
            'Stripe subscription item mismatch.'
        )

    if change.status == 'completed':

        return change

    pending_update = remote.get('pending_update')

    remote_quantity = remote_item.get('quantity')

    if change.direction == 'increase':

        invoice_id = stripe_id(
            remote.get('latest_invoice')
        )

        if not invoice_id:

            raise SeatChangeError(
                'Stripe did not return an adjustment invoice.'
            )

        client = stripe_client()

        invoice = stripe_dict(

            client.v1.invoices.retrieve(
                invoice_id
            )

        )

        if stripe_id(invoice.get('customer')) != account.stripe_customer_id:

            raise SeatChangeError(
                'Adjustment invoice customer mismatch.'
            )

        if invoice_subscription_id(invoice) != subscription.stripe_subscription_id:

            raise SeatChangeError(
                'Adjustment invoice subscription mismatch.'
            )

        if invoice.get('currency') != change.currency:

            raise SeatChangeError(
                'Adjustment invoice currency mismatch.'
            )

        if invoice.get('billing_reason') != 'subscription_update':

            raise SeatChangeError(
                'Stripe returned an unexpected invoice type.'
            )

        if (

            change.stripe_invoice_id

            and change.stripe_invoice_id != invoice_id

        ):

            raise SeatChangeError(
                'Adjustment invoice reference has changed.'
            )

        price = db.session.get(
            BillingPrice,
            item.billing_price_id
        )

        if not price:

            raise SeatChangeError(
                'The adjustment pricing record is missing.'
            )

        verify_seat_adjustment_invoice(
            invoice,
            change,
            item,
            price
        )

        change.stripe_invoice_id = invoice_id

        change.status = 'awaiting_payment'

        if pending_update:

            expires_at = pending_update.get(
                'expires_at'
            )

            if expires_at:

                change.expires = datetime.fromtimestamp(

                    expires_at,

                    tz=timezone.utc

                ).replace(tzinfo=None)

        elif remote_quantity != change.requested_quantity:

            change.status = 'requires_review'

            change.last_error = (
                'Stripe did not confirm the requested quantity.'
            )

    elif change.direction == 'decrease':

        if remote_quantity != change.requested_quantity:

            change.status = 'requires_review'

            change.last_error = (
                'Stripe did not confirm the seat reduction.'
            )

    return change


# =========================================================
# SEAT CHANGE STATUS RESPONSE
# =========================================================

def build_seat_change_response(change):

    item = db.session.get(

        BillingSubscriptionItem,

        change.subscription_item_id

    )

    payment_url = None

    invoice_status = None

    if (

        change.stripe_invoice_id

        and change.status == 'awaiting_payment'

    ):

        client = stripe_client()

        invoice = stripe_dict(

            client.v1.invoices.retrieve(
                change.stripe_invoice_id
            )

        )

        invoice_status = invoice.get('status')

        if invoice_status == 'open':

            payment_url = invoice.get(
                'hosted_invoice_url'
            )

    return {

        'change_id': change.id,

        'subscription_item_id': (
            change.subscription_item_id
        ),

        'status': change.status,

        'direction': change.direction,

        'previous_quantity': (
            change.previous_quantity
        ),

        'requested_quantity': (
            change.requested_quantity
        ),

        'current_quantity': item.quantity,

        'estimated_amount': (
            change.estimated_amount
        ),

        'amount_paid': change.amount_paid,

        'currency': change.currency,

        'invoice_status': invoice_status,

        'payment_url': payment_url,

        'completed': (

            change.completed.isoformat() + 'Z'

            if change.completed

            else None

        ),

        'expires': (

            change.expires.isoformat() + 'Z'

            if change.expires

            else None

        ),

        'message': change.last_error

    }


# =========================================================
# SEAT CHANGE RECOVERY STATE
# =========================================================

def mark_seat_change_for_review(change_id):

    db.session.rollback()

    change = BillingSeatChange.query.filter_by(

        id=change_id

    ).with_for_update().first()

    if not change:

        return

    if change.status in (

        'completed',

        'expired',

        'canceled',

        'failed'

    ):

        db.session.rollback()

        return

    change.status = 'requires_review'

    change.last_error = (

        'The seat adjustment could not be fully confirmed. '

        'Do not submit another adjustment until '

        'the existing request has been resolved.'

    )

    db.session.commit()


# =========================================================
# SEAT CHANGE TRANSACTION COORDINATOR
# =========================================================

def execute_seat_change(item_id, confirmation_token):

    if not seat_execution_enabled():
        abort(403)

    change_id = None

    try:

        # ---------------------------------------------
        # STAGE 1: AUTHORIZE AND VALIDATE
        # ---------------------------------------------

        context = get_seat_change_context(
            item_id,
            lock=True
        )

        payload = validate_seat_preview_token(
            context,
            confirmation_token
        )

        # Recalculate the approved preview using the
        # original proration timestamp.

        fresh_preview = preview_seat_change(

            context,

            payload['requested_quantity'],

            proration_date=payload['proration_date']

        )

        if (
            fresh_preview['immediate_amount']
            != payload['immediate_amount']
        ):

            raise SeatChangeError(
                'The adjustment price has changed. '
                'Please request another preview.'
            )

        subscription_id = (
            context['subscription'].stripe_subscription_id
        )

        stripe_item_id = (
            context['item'].stripe_item_id
        )

        change = create_pending_seat_change(
            context,
            payload
        )

        change_id = change.id

        # Persist the adjustment and release database locks
        # before performing the external Stripe request.

        db.session.commit()

        # ---------------------------------------------
        # STAGE 2: SUBMIT STRIPE MODIFICATION
        # ---------------------------------------------

        change = db.session.get(
            BillingSeatChange,
            change_id
        )

        remote = submit_stripe_seat_change(

            change,

            subscription_id,

            stripe_item_id

        )

        # ---------------------------------------------
        # STAGE 3: RECORD STRIPE RESPONSE
        # ---------------------------------------------

        change = record_stripe_seat_result(
            change_id,
            remote
        )

        db.session.commit()

        # ---------------------------------------------
        # STAGE 4: SYNCHRONIZE LICENSE
        # ---------------------------------------------

        synchronized = synchronize_subscription(
            subscription_id
        )

        if not synchronized:

            raise SeatChangeError(
                'The modified subscription could not '
                'be synchronized.'
            )

        update_license_access(synchronized)

        db.session.commit()

        # ---------------------------------------------
        # STAGE 5: RETURN CONFIRMED STATUS
        # ---------------------------------------------

        change = db.session.get(
            BillingSeatChange,
            change_id
        )

        return build_seat_change_response(change)

    except Exception:

        db.session.rollback()

        if change_id is not None:

            mark_seat_change_for_review(
                change_id
            )

        raise


# =========================================================
# COMPANY SEAT CHANGE EXECUTION ENDPOINT
# =========================================================

@accounts.post(
    '/company/billing/seats/<int:item_id>/execute'
)
@limiter.limit('5 per minute')
def company_seat_execute(item_id):

    if not seat_execution_enabled():
        abort(403)

    data = request.get_json(silent=True)

    if not isinstance(data, dict):

        return jsonify({

            'success': False,

            'error': 'Invalid adjustment request.'

        }), 400

    confirmation_token = data.get(
        'confirmation_token'
    )

    if not isinstance(confirmation_token, str):

        return jsonify({

            'success': False,

            'error': (
                'A valid confirmation token is required.'
            )

        }), 400

    try:

        result = execute_seat_change(

            item_id,

            confirmation_token

        )

        response = jsonify({

            'success': True,

            'change': result

        })

        response.headers['Cache-Control'] = 'no-store'

        return response

    except SeatChangeError as exc:

        db.session.rollback()

        response = jsonify({

            'success': False,

            'error': str(exc)

        })

        response.headers['Cache-Control'] = 'no-store'

        return response, 400

    except stripe.StripeError:

        db.session.rollback()

        current_app.logger.exception(
            'Stripe seat adjustment execution failed.'
        )

        response = jsonify({

            'success': False,

            'error': (

                'The seat adjustment could not be '

                'confirmed. Check its status before '

                'attempting another adjustment.'

            )

        })

        response.headers['Cache-Control'] = 'no-store'

        return response, 502

    except Exception as exc:

        from werkzeug.exceptions import HTTPException

        db.session.rollback()

        if isinstance(exc, HTTPException):
            raise

        current_app.logger.exception(
            'Company seat adjustment execution failed.'
        )

        response = jsonify({

            'success': False,

            'error': (

                'The adjustment could not be completed. '

                'Please check the subscription status.'

            )

        })

        response.headers['Cache-Control'] = 'no-store'

        return response, 500


# =========================================================
# COMPANY SEAT CHANGE STATUS ENDPOINT
# =========================================================

@accounts.get(
    '/company/billing/seats/<int:item_id>/status'
)
@limiter.limit('60 per minute')
def company_seat_status(item_id):

    try:

        context = get_seat_change_context(
            item_id,
            lock=False
        )

        change = BillingSeatChange.query.filter_by(

            subscription_item_id=item_id

        ).order_by(

            BillingSeatChange.id.desc()

        ).first()

        if not change:

            response = jsonify({

                'success': True,

                'change': None,

                'current_quantity': (
                    context['item'].quantity
                ),

                'pending': False

            })

        else:

            response = jsonify({

                'success': True,

                'change': build_seat_change_response(
                    change
                ),

                'current_quantity': (
                    context['item'].quantity
                ),

                'pending': change.pending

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
            'Stripe seat adjustment status lookup failed.'
        )

        response = jsonify({

            'success': False,

            'error': (

                'Unable to retrieve the adjustment status.'

            )

        })

        response.headers['Cache-Control'] = 'no-store'

        return response, 502
