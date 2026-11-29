
import logging

from management import db

from billing import (
    BillingFinancialRestriction,
    stripe_client,
    now
)

from billing_financial import (
    resolve_financial_charge,
    FinancialVerificationError
)

from billing_webhooks import (
    stripe_dict,
    stripe_id,
    stripe_live_mode
)

from licensing import License


logger = logging.getLogger(
    'guardian.billing.financial'
)


# =========================================================
# FINANCIAL RESTRICTION STORAGE
# =========================================================

def save_financial_restriction(
    context,
    object_id,
    restriction_type,
    status,
    amount,
    reason
):

    charge = context['charge']
    account = context['account']
    invoice = context['invoice']
    intent = context['payment_intent']
    item = context['item']

    if isinstance(amount, bool):
        raise FinancialVerificationError(
            'Invalid financial restriction amount.'
        )

    if not isinstance(amount, int) or amount < 0:
        raise FinancialVerificationError(
            'Invalid financial restriction amount.'
        )

    # Serialize financial changes affecting
    # the same license.

    license = License.query.filter_by(

        id=context['license'].id

    ).populate_existing().with_for_update().one()

    restriction = (
        BillingFinancialRestriction.query.filter_by(

            stripe_object_id=object_id

        ).with_for_update().one_or_none()
    )

    if restriction:

        if (

            restriction.billing_account_id != account.id

            or restriction.license_id != license.id

            or restriction.stripe_charge_id != charge['id']

            or restriction.restriction_type != restriction_type

        ):

            raise FinancialVerificationError(
                'Existing financial restriction ownership mismatch.'
            )

        # Do not downgrade a confirmed terminal
        # financial restriction to a pending state.

        if restriction.status == 'permanent':

            return restriction

    else:

        restriction = BillingFinancialRestriction(

            billing_account_id=account.id,

            license_id=license.id,

            subscription_item_id=item.id,

            stripe_charge_id=charge['id'],

            stripe_invoice_id=invoice['id'],

            stripe_payment_intent_id=intent['id'],

            stripe_object_id=object_id,

            restriction_type=restriction_type,

            currency=charge['currency']

        )

        db.session.add(restriction)

    restriction.status = status

    restriction.amount = amount

    restriction.reason = reason

    restriction.coverage_start = context['coverage_start']

    restriction.coverage_end = context['coverage_end']

    if status in ('released', 'permanent'):

        if not restriction.resolved:

            restriction.resolved = now()

    else:

        restriction.resolved = None

    db.session.flush()

    logger.info(

        'Financial restriction %s: type=%s status=%s license=%s',

        object_id,

        restriction_type,

        status,

        license.id

    )

    return restriction


# =========================================================
# REFUND PROCESSING
# =========================================================

def handle_charge_refunded(event_object):

    charge_id = event_object.get('id')

    context = resolve_financial_charge(
        charge_id
    )

    if not context:

        return 'ignored'

    charge = context['charge']

    captured_amount = charge.get(
        'amount_captured',
        charge['amount']
    )

    refunded_amount = charge.get(
        'amount_refunded',
        0
    )

    if (

        isinstance(captured_amount, bool)

        or not isinstance(captured_amount, int)

        or captured_amount <= 0

        or isinstance(refunded_amount, bool)

        or not isinstance(refunded_amount, int)

        or refunded_amount < 0

        or refunded_amount > captured_amount

    ):

        raise FinancialVerificationError(
            'Invalid refunded charge amounts.'
        )

    # Verify the actual refund objects rather than
    # relying solely on the charge's aggregate amount.

    refunds = stripe_client().v1.refunds.list(

        params={

            'charge': charge_id,

            'limit': 100

        }

    )

    successful_amount = 0

    for raw_refund in refunds.auto_paging_iter():

        refund = stripe_dict(raw_refund)

        if refund.get('status') != 'succeeded':

            continue

        if stripe_id(refund.get('charge')) != charge_id:

            raise FinancialVerificationError(
                'Refund charge mismatch.'
            )

        if refund.get('currency') != charge['currency']:

            raise FinancialVerificationError(
                'Refund currency mismatch.'
            )

        amount = refund.get('amount')

        if (

            isinstance(amount, bool)

            or not isinstance(amount, int)

            or amount <= 0

        ):

            raise FinancialVerificationError(
                'Invalid refund amount.'
            )

        successful_amount += amount

    if successful_amount > captured_amount:

        raise FinancialVerificationError(
            'Successful refunds exceed captured amount.'
        )

    status = 'requires_review'

    reason = 'Refund requires financial review.'

    if successful_amount == 0:

        reason = (
            'Refund has not been confirmed successful.'
        )

    elif context['payment_type'] == 'seat_adjustment':

        reason = (
            'Additional seat purchase refunded. '
            'Seat quantity requires manual review.'
        )

    elif context['payment_type'] != 'subscription':

        reason = (
            'Unsupported payment type refunded.'
        )

    elif successful_amount < captured_amount:

        reason = (
            'Partial subscription payment refund.'
        )

    elif (

        successful_amount == captured_amount

        and successful_amount == context['invoice'].get(
            'amount_paid'
        )

        and context['coverage_start']

        and context['coverage_end']

    ):

        status = 'permanent'

        reason = (
            'Full subscription payment refunded.'
        )

    # One aggregate refund restriction per charge.
    # Multiple partial refunds can eventually
    # become a full refund.

    save_financial_restriction(

        context=context,

        object_id=f'refund:{charge_id}',

        restriction_type='refund',

        status=status,

        amount=successful_amount,

        reason=reason

    )

    return 'processed'


# =========================================================
# DISPUTE PROCESSING
# =========================================================

def handle_charge_dispute(event_object):

    dispute_id = event_object.get('id')

    if (

        not isinstance(dispute_id, str)

        or not dispute_id.startswith('dp_')

    ):

        raise FinancialVerificationError(
            'Invalid Stripe dispute ID.'
        )

    # Retrieve the current dispute rather than
    # trusting a potentially outdated event snapshot.

    dispute = stripe_dict(

        stripe_client().v1.disputes.retrieve(
            dispute_id
        )

    )

    if dispute.get('id') != dispute_id:

        raise FinancialVerificationError(
            'Dispute ID mismatch.'
        )

    if dispute.get('livemode') != stripe_live_mode():

        raise FinancialVerificationError(
            'Dispute environment mismatch.'
        )

    charge_id = stripe_id(
        dispute.get('charge')
    )

    context = resolve_financial_charge(
        charge_id
    )

    if not context:

        return 'ignored'

    charge = context['charge']

    if dispute.get('currency') != charge['currency']:

        raise FinancialVerificationError(
            'Dispute currency mismatch.'
        )

    amount = dispute.get('amount')

    if (

        isinstance(amount, bool)

        or not isinstance(amount, int)

        or amount <= 0

    ):

        raise FinancialVerificationError(
            'Invalid dispute amount.'
        )

    remote_status = dispute.get('status')

    status = 'requires_review'

    reason = (
        f'Stripe dispute status: {remote_status}.'
    )

    if remote_status == 'won':

        status = 'released'

        reason = 'Payment dispute won.'

    elif context['payment_type'] == 'seat_adjustment':

        reason = (
            'Disputed additional seat purchase. '
            'Seat quantity requires manual review.'
        )

    elif context['payment_type'] != 'subscription':

        reason = (
            'Unsupported disputed payment type.'
        )

    elif remote_status == 'lost':

        status = 'permanent'

        reason = 'Subscription payment dispute lost.'

    elif remote_status in (

        'needs_response',

        'under_review'

    ):

        status = 'active'

        reason = (
            'Subscription payment dispute is open.'
        )

    save_financial_restriction(

        context=context,

        object_id=dispute_id,

        restriction_type='dispute',

        status=status,

        amount=amount,

        reason=reason

    )

    return 'processed'
