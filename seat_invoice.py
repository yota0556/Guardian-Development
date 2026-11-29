
"""Verification of Stripe seat adjustment invoices."""

from billing import stripe_client


def object_dict(value):

    if isinstance(value, dict):
        return value

    return value.to_dict()


def object_id(value):

    if isinstance(value, str):
        return value

    if value:
        return value.get('id')

    return None


def verify_seat_adjustment_invoice(
    invoice,
    change,
    item,
    price
):

    if invoice.get('billing_reason') != 'subscription_update':

        raise ValueError(
            'Unexpected seat adjustment invoice type.'
        )

    client = stripe_client()

    lines = client.v1.invoices.line_items.list(
        invoice['id'],
        params={'limit': 100}
    )

    matching_line = False

    for raw_line in lines.auto_paging_iter():

        line = object_dict(raw_line)

        parent = line.get('parent') or {}

        details = parent.get(
            'subscription_item_details'
        ) or {}

        pricing = line.get('pricing') or {}

        price_details = pricing.get(
            'price_details'
        ) or {}

        line_item_id = object_id(
            line.get('subscription_item')
            or details.get('subscription_item')
        )

        line_price_id = object_id(
            line.get('price')
            or price_details.get('price')
        )

        is_proration = (
            line.get('proration')
            or details.get('proration')
        )

        if line_item_id != item.stripe_item_id:
            continue

        if line_price_id != price.stripe_price_id:
            continue

        if not is_proration:
            continue

        if line.get('quantity') != change.requested_quantity:
            continue

        if line.get('amount', 0) < 0:
            continue

        matching_line = True

    if not matching_line:

        raise ValueError(
            'The invoice does not contain the requested '
            'seat adjustment.'
        )

    return True
