import logging

from datetime import timedelta

from sqlalchemy import or_

from management import db

from billing import (
    BillingAccount,
    BillingPrice,
    BillingSubscription,
    BillingSubscriptionItem,
    BillingRevenueEstimate,
    stripe_client,
    reconciliation_interval,
    now
)

from billing_webhooks import (
    stripe_dict,
    stripe_id,
    stripe_datetime,
    invoice_line_item_id,
    invoice_line_price_id
)


logger = logging.getLogger(
    'guardian.billing.revenue'
)

REVENUE_BATCH_SIZE = 100


# =========================================================
# RECURRING INVOICE PREVIEW
# =========================================================

def preview_recurring_revenue(
    account,
    subscription,
    item,
    price,
    quantity=None
):

    if quantity is None:
        quantity = item.quantity

    if not isinstance(quantity, int) or quantity < 1:
        raise ValueError('Invalid subscription quantity.')

    if not account.stripe_customer_id:
        raise ValueError('Missing Stripe customer.')

    if not subscription.stripe_subscription_id:
        raise ValueError('Missing Stripe subscription.')

    if not item.stripe_item_id:
        raise ValueError('Missing Stripe subscription item.')

    if not price.stripe_price_id:
        raise ValueError('Missing Stripe price.')

    client = stripe_client()

    params = {

        'customer': account.stripe_customer_id,

        'subscription': (
            subscription.stripe_subscription_id
        ),

        'preview_mode': 'recurring'

    }

    if quantity != item.quantity:

        params['subscription_details'] = {

            'items': [

                {

                    'id': item.stripe_item_id,

                    'quantity': quantity

                }

            ],

            'proration_behavior': 'none'

        }

    invoice = stripe_dict(

        client.v1.invoices.create_preview(
            params=params
        )

    )

    # =====================================================
    # VERIFY PREVIEW OWNERSHIP
    # =====================================================

    if stripe_id(invoice.get('customer')) != (
        account.stripe_customer_id
    ):

        raise ValueError(
            'Invoice preview customer mismatch.'
        )

    if invoice.get('currency') != price.currency:

        raise ValueError(
            'Invoice preview currency mismatch.'
        )

    lines = invoice.get('lines') or {}

    if lines.get('has_more'):

        raise ValueError(
            'Recurring preview contains additional '
            'unverified invoice lines.'
        )

    matching_lines = []

    # =====================================================
    # IDENTIFY RECURRING SUBSCRIPTION LINE
    # =====================================================

    for raw_line in lines.get('data', []):

        line = stripe_dict(raw_line)

        if invoice_line_item_id(line) != (
            item.stripe_item_id
        ):

            continue

        if invoice_line_price_id(line) != (
            price.stripe_price_id
        ):

            continue

        parent = line.get('parent') or {}

        details = parent.get(
            'subscription_item_details'
        ) or {}

        if line.get('proration') or details.get(
            'proration'
        ):

            continue

        if line.get('quantity') != quantity:

            continue

        matching_lines.append(line)

    if len(matching_lines) != 1:

        raise ValueError(
            'Unable to identify a unique recurring '
            'subscription invoice line.'
        )

    line = matching_lines[0]

    # =====================================================
    # CALCULATE RECURRING AMOUNTS
    # =====================================================

    gross_amount = line.get('amount')

    if (
        type(gross_amount) is not int
        or gross_amount < 0
    ):

        raise ValueError(
            'Invalid recurring invoice amount.'
        )

    discount_amount = 0

    for raw_discount in (
        line.get('discount_amounts') or []
    ):

        discount = stripe_dict(raw_discount)

        amount = discount.get('amount')

        if type(amount) is not int or amount < 0:

            raise ValueError(
                'Invalid recurring discount amount.'
            )

        discount_amount += amount

    if discount_amount > gross_amount:

        raise ValueError(
            'Recurring discounts exceed gross amount.'
        )

    net_amount = gross_amount - discount_amount

    period = line.get('period') or {}

    renewal_at = stripe_datetime(
        period.get('start')
    )

    return {

        'currency': price.currency,

        'quantity': quantity,

        'gross_amount': gross_amount,

        'discount_amount': discount_amount,

        'net_amount': net_amount,

        'renewal_at': renewal_at

    }


# =========================================================
# SYNCHRONIZE INDIVIDUAL REVENUE ESTIMATE
# =========================================================

def synchronize_revenue_estimate(item_id):

    item = db.session.get(
        BillingSubscriptionItem,
        item_id
    )

    if not item or not item.active:
        return 'skipped'

    subscription = db.session.get(

        BillingSubscription,

        item.subscription_id

    )

    if not subscription:
        return 'skipped'

    if subscription.status != 'active':
        return 'skipped'

    if subscription.cancel_at_period_end:
        return 'skipped'

    if subscription.cancel_at:
        return 'skipped'

    account = db.session.get(

        BillingAccount,

        subscription.billing_account_id

    )

    price = db.session.get(

        BillingPrice,

        item.billing_price_id

    )

    if not account or not price:
        return 'skipped'

    if price.billing_type != 'subscription':
        return 'skipped'

    # Capture the current local subscription state.

    expected_quantity = item.quantity

    expected_price_id = item.billing_price_id

    expected_period_end = item.current_period_end

    expected_subscription_id = item.subscription_id

    result = preview_recurring_revenue(

        account,

        subscription,

        item,

        price

    )

    # Release the previous transaction before locking.

    db.session.rollback()

    item = (

        BillingSubscriptionItem.query

        .filter_by(id=item_id)

        .populate_existing()

        .with_for_update()

        .first()

    )

    if not item or not item.active:
        db.session.rollback()
        return 'skipped'

    if (

        item.quantity != expected_quantity

        or item.billing_price_id != expected_price_id

        or item.current_period_end != expected_period_end

        or item.subscription_id != expected_subscription_id

    ):

        db.session.rollback()

        return 'changed'

    subscription = db.session.get(

        BillingSubscription,

        item.subscription_id

    )

    if (

        not subscription

        or subscription.status != 'active'

        or subscription.cancel_at_period_end

        or subscription.cancel_at

    ):

        db.session.rollback()

        return 'skipped'

    estimate = db.session.get(

        BillingRevenueEstimate,

        item.id

    )

    if not estimate:

        estimate = BillingRevenueEstimate(

            subscription_item_id=item.id

        )

        db.session.add(estimate)

    estimate.currency = result['currency']

    estimate.quantity = result['quantity']

    estimate.gross_amount = result['gross_amount']

    estimate.discount_amount = result['discount_amount']

    estimate.net_amount = result['net_amount']

    estimate.renewal_at = result['renewal_at']

    estimate.synchronized_at = now()

    db.session.commit()

    return 'synchronized'


# =========================================================
# REVENUE RECONCILIATION
# =========================================================

def reconcile_revenue_estimates():

    results = {

        'checked': 0,

        'synchronized': 0,

        'skipped': 0,

        'changed': 0,

        'failed': 0

    }

    cutoff = now() - timedelta(

        seconds=reconciliation_interval()

    )

    candidates = (

        db.session.query(
            BillingSubscriptionItem.id
        )

        .join(

            BillingSubscription,

            BillingSubscription.id
            == BillingSubscriptionItem.subscription_id

        )

        .outerjoin(

            BillingRevenueEstimate,

            BillingRevenueEstimate.subscription_item_id
            == BillingSubscriptionItem.id

        )

        .filter(

            BillingSubscriptionItem.active.is_(True),

            BillingSubscription.status == 'active',

            BillingSubscription.cancel_at_period_end.is_(
                False
            ),

            BillingSubscription.cancel_at.is_(None),

            or_(

                BillingRevenueEstimate.synchronized_at.is_(
                    None
                ),

                BillingRevenueEstimate.synchronized_at
                <= cutoff,

                BillingRevenueEstimate.quantity
                != BillingSubscriptionItem.quantity

            )

        )

        .order_by(

            BillingRevenueEstimate.synchronized_at
            .asc()
            .nullsfirst(),

            BillingSubscriptionItem.id.asc()

        )

        .limit(REVENUE_BATCH_SIZE)

        .all()

    )

    item_ids = [
        candidate[0]
        for candidate in candidates
    ]

    db.session.rollback()

    for item_id in item_ids:

        results['checked'] += 1

        try:

            status = synchronize_revenue_estimate(
                item_id
            )

            results[status] += 1

        except Exception:

            db.session.rollback()

            results['failed'] += 1

            logger.exception(

                'Revenue synchronization failed '
                'for subscription item %s.',

                item_id

            )

        finally:

            db.session.remove()

    return results