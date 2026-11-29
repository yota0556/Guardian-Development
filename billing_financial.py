
from management import db

from billing import (
    BillingAccount,
    BillingPrice,
    BillingSubscription,
    BillingSubscriptionItem,
    BillingSeatChange,
    stripe_client
)

from licensing import License

from billing_webhooks import (
    stripe_dict,
    stripe_id,
    stripe_datetime,
    stripe_live_mode,
    invoice_subscription_id,
    invoice_line_item_id,
    invoice_line_price_id
)


# =========================================================
# FINANCIAL VERIFICATION EXCEPTIONS
# =========================================================

class FinancialVerificationError(ValueError):

    pass


# =========================================================
# STRIPE CHARGE VERIFICATION
# =========================================================

def retrieve_verified_charge(charge_id):

    if not isinstance(charge_id, str):

        raise FinancialVerificationError(
            'Invalid Stripe charge ID.'
        )

    if not charge_id.startswith('ch_'):

        raise FinancialVerificationError(
            'Invalid Stripe charge ID.'
        )

    client = stripe_client()

    charge = stripe_dict(

        client.v1.charges.retrieve(
            charge_id
        )

    )

    if charge.get('id') != charge_id:

        raise FinancialVerificationError(
            'Stripe charge ID mismatch.'
        )

    if charge.get('livemode') != stripe_live_mode():

        raise FinancialVerificationError(
            'Stripe charge environment mismatch.'
        )

    if charge.get('status') != 'succeeded':

        raise FinancialVerificationError(
            'Stripe charge was not successful.'
        )

    if not charge.get('paid'):

        raise FinancialVerificationError(
            'Stripe charge has not been paid.'
        )

    amount = charge.get('amount')

    if (
        isinstance(amount, bool)
        or not isinstance(amount, int)
        or amount <= 0
    ):

        raise FinancialVerificationError(
            'Invalid Stripe charge amount.'
        )

    return charge


# =========================================================
# BILLING ACCOUNT OWNERSHIP
# =========================================================

def resolve_charge_account(charge):

    customer_id = stripe_id(
        charge.get('customer')
    )

    if not customer_id:

        return None

    account = BillingAccount.query.filter_by(

        stripe_customer_id=customer_id

    ).one_or_none()

    if not account:

        return None

    if bool(account.customer_id) == bool(account.company_id):

        raise FinancialVerificationError(
            'Invalid billing account ownership.'
        )

    return account


# =========================================================
# PAYMENT INTENT VERIFICATION
# =========================================================

def retrieve_charge_payment_intent(charge):

    payment_intent_id = stripe_id(

        charge.get('payment_intent')

    )

    if not payment_intent_id:

        raise FinancialVerificationError(
            'Charge has no associated payment intent.'
        )

    intent = stripe_dict(

        stripe_client().v1.payment_intents.retrieve(
            payment_intent_id
        )

    )

    if intent.get('id') != payment_intent_id:

        raise FinancialVerificationError(
            'Payment intent ID mismatch.'
        )

    if intent.get('livemode') != stripe_live_mode():

        raise FinancialVerificationError(
            'Payment intent environment mismatch.'
        )

    if stripe_id(

        intent.get('customer')

    ) != stripe_id(charge.get('customer')):

        raise FinancialVerificationError(
            'Payment intent customer mismatch.'
        )

    if intent.get('currency') != charge.get('currency'):

        raise FinancialVerificationError(
            'Payment intent currency mismatch.'
        )

    if stripe_id(

        intent.get('latest_charge')

    ) != charge.get('id'):

        raise FinancialVerificationError(
            'Payment intent charge mismatch.'
        )

    return intent


# =========================================================
# INVOICE PAYMENT VERIFICATION
# =========================================================

def resolve_charge_invoice(charge, intent):

    client = stripe_client()

    candidate_ids = set()

    # Support Stripe API versions that expose
    # the invoice directly on the charge or intent.

    for obj in (charge, intent):

        invoice_id = stripe_id(
            obj.get('invoice')
        )

        if invoice_id:

            candidate_ids.add(invoice_id)

    # Newer Stripe API versions associate payment
    # intents with invoices through InvoicePayment.

    payments = client.v1.invoice_payments.list(

        params={

            'payment': {

                'type': 'payment_intent',

                'payment_intent': intent['id']

            },

            'limit': 100

        }

    )

    for raw_payment in payments.auto_paging_iter():

        payment = stripe_dict(raw_payment)

        details = payment.get('payment') or {}

        if details.get('type') != 'payment_intent':

            continue

        if stripe_id(

            details.get('payment_intent')

        ) != intent['id']:

            continue

        if payment.get('status') != 'paid':

            continue

        invoice_id = stripe_id(

            payment.get('invoice')

        )

        if invoice_id:

            candidate_ids.add(invoice_id)

    if not candidate_ids:

        raise FinancialVerificationError(
            'No verified invoice found for this charge.'
        )

    if len(candidate_ids) != 1:

        raise FinancialVerificationError(
            'Charge has ambiguous invoice associations.'
        )

    invoice_id = next(iter(candidate_ids))

    invoice = stripe_dict(

        client.v1.invoices.retrieve(
            invoice_id
        )

    )

    if invoice.get('id') != invoice_id:

        raise FinancialVerificationError(
            'Invoice ID mismatch.'
        )

    if invoice.get('livemode') != stripe_live_mode():

        raise FinancialVerificationError(
            'Invoice environment mismatch.'
        )

    if stripe_id(

        invoice.get('customer')

    ) != stripe_id(charge.get('customer')):

        raise FinancialVerificationError(
            'Invoice customer mismatch.'
        )

    if invoice.get('currency') != charge.get('currency'):

        raise FinancialVerificationError(
            'Invoice currency mismatch.'
        )

    return invoice


# =========================================================
# SUBSCRIPTION AND LICENSE OWNERSHIP
# =========================================================

def resolve_financial_subscription(account, invoice):

    stripe_subscription_id = invoice_subscription_id(
        invoice
    )

    if not stripe_subscription_id:

        raise FinancialVerificationError(
            'Invoice has no supported subscription association.'
        )

    subscription = BillingSubscription.query.filter_by(

        stripe_subscription_id=stripe_subscription_id

    ).one_or_none()

    if not subscription:

        raise FinancialVerificationError(
            'Guardian subscription was not found.'
        )

    if subscription.billing_account_id != account.id:

        raise FinancialVerificationError(
            'Subscription billing account mismatch.'
        )

    items = BillingSubscriptionItem.query.filter_by(

        subscription_id=subscription.id

    ).all()

    if len(items) != 1:

        raise FinancialVerificationError(
            'Unsupported subscription item configuration.'
        )

    item = items[0]

    price = db.session.get(

        BillingPrice,

        item.billing_price_id

    )

    if not price:

        raise FinancialVerificationError(
            'Subscription price was not found.'
        )

    if invoice.get('currency') != price.currency:

        raise FinancialVerificationError(
            'Subscription price currency mismatch.'
        )

    if not item.license_id:

        raise FinancialVerificationError(
            'Subscription has no associated license.'
        )

    license = db.session.get(

        License,

        item.license_id

    )

    if not license:

        raise FinancialVerificationError(
            'Associated license was not found.'
        )

    if (

        license.source != 'stripe'

        or license.kind != 'subscription'

        or license.customer_id != account.customer_id

        or license.company_id != account.company_id

        or license.product != price.product

    ):

        raise FinancialVerificationError(
            'Financial license ownership mismatch.'
        )

    return subscription, item, price, license


# =========================================================
# SUBSCRIPTION PAYMENT COVERAGE
# =========================================================

def resolve_invoice_coverage(invoice, item, price):

    lines = stripe_client().v1.invoices.line_items.list(

        invoice['id'],

        params={'limit': 100}

    )

    periods = set()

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

        period = line.get('period') or {}

        start = stripe_datetime(
            period.get('start')
        )

        end = stripe_datetime(
            period.get('end')
        )

        if not start or not end or end <= start:

            raise FinancialVerificationError(
                'Invalid invoice coverage period.'
            )

        periods.add((start, end))

    if len(periods) != 1:

        raise FinancialVerificationError(
            'Invoice coverage period is missing or ambiguous.'
        )

    return next(iter(periods))


# =========================================================
# COMPLETE FINANCIAL CONTEXT
# =========================================================

def resolve_financial_charge(charge_id):

    charge = retrieve_verified_charge(
        charge_id
    )

    account = resolve_charge_account(
        charge
    )

    # Stripe accounts may contain payments
    # unrelated to Guardian's billing system.

    if not account:

        return None

    intent = retrieve_charge_payment_intent(
        charge
    )

    invoice = resolve_charge_invoice(

        charge,

        intent

    )

    subscription, item, price, license = (

        resolve_financial_subscription(

            account,

            invoice

        )

    )

    seat_change = None

    coverage_start = None

    coverage_end = None

    payment_type = 'requires_review'

    billing_reason = invoice.get('billing_reason')

    # =====================================================
    # ADDITIONAL SEAT PURCHASE
    # =====================================================

    if billing_reason == 'subscription_update':

        seat_change = BillingSeatChange.query.filter_by(

            stripe_invoice_id=invoice['id']

        ).one_or_none()

        if seat_change:

            if seat_change.subscription_item_id != item.id:

                raise FinancialVerificationError(
                    'Seat adjustment ownership mismatch.'
                )

            if seat_change.direction != 'increase':

                raise FinancialVerificationError(
                    'Unexpected paid seat adjustment direction.'
                )

            payment_type = 'seat_adjustment'

    # =====================================================
    # REGULAR SUBSCRIPTION PAYMENT
    # =====================================================

    elif billing_reason in (

        'subscription_create',

        'subscription_cycle'

    ):

        coverage_start, coverage_end = (

            resolve_invoice_coverage(

                invoice,

                item,

                price

            )

        )

        payment_type = 'subscription'

    return {

        'charge': charge,

        'payment_intent': intent,

        'invoice': invoice,

        'account': account,

        'subscription': subscription,

        'item': item,

        'price': price,

        'license': license,

        'seat_change': seat_change,

        'payment_type': payment_type,

        'coverage_start': coverage_start,

        'coverage_end': coverage_end

    }
