
def validate_paid_subscription_invoice(invoice):

    if invoice.get('status') != 'paid':

        raise ValueError(
            'Invoice has not been paid.'
        )

    if invoice.get('billing_reason') not in (

        'subscription_create',

        'subscription_cycle'

    ):

        raise ValueError(
            'Unsupported subscription invoice reason.'
        )

    fields = (

        'amount_due',

        'amount_paid',

        'amount_remaining',

        'total'

    )

    for field in fields:

        value = invoice.get(field)

        if (

            isinstance(value, bool)

            or not isinstance(value, int)

        ):

            raise ValueError(
                f'Invalid invoice field: {field}'
            )

    amount_due = invoice['amount_due']

    amount_paid = invoice['amount_paid']

    amount_remaining = invoice['amount_remaining']

    total = invoice['total']

    if (

        amount_due < 0

        or amount_paid < 0

        or amount_remaining != 0

    ):

        raise ValueError(
            'Invoice contains invalid payment amounts.'
        )

    # Standard paid subscription invoice.

    if amount_paid > 0:

        if amount_paid < amount_due:

            raise ValueError(
                'Invoice payment is incomplete.'
            )

        return 'paid'

    # Zero-dollar invoices must have no outstanding
    # payment requirement.

    if amount_due != 0 or total != 0:

        raise ValueError(
            'Unsupported zero-dollar invoice.'
        )

    discounts = invoice.get(
        'total_discount_amounts'
    ) or []

    discount_total = 0

    for discount in discounts:

        amount = discount.get('amount')

        if (

            isinstance(amount, bool)

            or not isinstance(amount, int)

            or amount < 0

        ):

            raise ValueError(
                'Invalid invoice discount amount.'
            )

        discount_total += amount

    if discount_total <= 0:

        raise ValueError(
            'Zero-dollar invoice has no verified discount.'
        )

    return 'discounted'
