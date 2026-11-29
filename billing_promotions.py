
import re
import secrets

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from math import ceil

from billing_webhooks import stripe_dict

import stripe

from flask import (
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
    current_app
)

from flask_login import login_required

from management import (
    db,
    admin,
    limiter,
    Product,
    audit
)

from billing import (
    BillingAccount,
    BillingPrice,
    stripe_client
)

from billing_admin import (
    require_stripe_configuration,
    product_name
)


# =========================================================
# FORM VALIDATION
# =========================================================

def optional_integer(name, minimum, maximum):

    value = request.form.get(name, '').strip()

    if not value:
        return None

    if not value.isascii() or not value.isdigit():
        raise ValueError(f'Invalid {name}.')

    if len(value) > 10:
        raise ValueError(f'Invalid {name}.')

    value = int(value)

    if not minimum <= value <= maximum:
        raise ValueError(f'Invalid {name}.')

    return value


def decimal_value(name):

    try:

        value = Decimal(
            request.form.get(name, '').strip()
        )

    except InvalidOperation:

        raise ValueError('Invalid discount amount.')

    if not value.is_finite():
        raise ValueError('Invalid discount amount.')

    if value <= 0:
        raise ValueError('Discount must be greater than zero.')

    if value != value.quantize(Decimal('0.01')):
        raise ValueError('Maximum two decimal places allowed.')

    return value


def available_promotion_products():

    eligible_products = (

        db.session.query(BillingPrice.product)

        .filter(
            BillingPrice.stripe_product_id.isnot(None)
        )

        .distinct()

    )

    return (

        Product.query

        .filter(
            Product.slug.in_(eligible_products)
        )

        .order_by(Product.slug)

        .all()

    )


def parse_promotion_form():

    code = request.form.get(
        'code', ''
    ).strip().upper()

    if not re.fullmatch(r'[A-Z0-9]{1,50}', code):

        raise ValueError(
            'Use 1–50 letters or numbers for the code.'
        )

    name = request.form.get(
        'name', ''
    ).strip()

    if not name or len(name) > 40:

        raise ValueError(
            'Promotion name must contain 1–40 characters.'
        )

    discount_type = request.form.get(
        'discount_type', ''
    )

    amount = decimal_value('amount')

    duration = request.form.get(
        'duration', ''
    )

    if duration not in (
        'once',
        'repeating',
        'forever'
    ):

        raise ValueError('Invalid discount duration.')

    coupon_params = {

        'name': name,

        'duration': duration,

        'metadata': {

            'guardian_managed': 'true',

            'guardian_promotion_code': code

        }

    }

    if discount_type == 'percent':

        if amount > 100:

            raise ValueError(
                'Percentage cannot exceed 100%.'
            )

        coupon_params['percent_off'] = float(amount)

    elif discount_type == 'fixed':

        if amount > Decimal('100000'):

            raise ValueError(
                'Fixed discount amount is too large.'
            )

        coupon_params['amount_off'] = int(
            amount * 100
        )

        coupon_params['currency'] = 'usd'

    else:

        raise ValueError('Invalid discount type.')

    if duration == 'repeating':

        months = optional_integer(
            'duration_months',
            1,
            120
        )

        if months is None:

            raise ValueError(
                'Enter the number of discount months.'
            )

        coupon_params['duration_in_months'] = months

    # =====================================================
    # PRODUCT RESTRICTIONS
    # =====================================================

    selected_products = set(

        request.form.getlist('products')

    )

    if selected_products:

        stripe_products = set()

        for slug in selected_products:

            prices = BillingPrice.query.filter_by(

                product=slug

            ).all()

            ids = {

                price.stripe_product_id

                for price in prices

                if price.stripe_product_id

            }

            if not ids:

                raise ValueError(
                    f'Product {slug} is not published to Stripe.'
                )

            stripe_products.update(ids)

        coupon_params['applies_to'] = {

            'products': sorted(stripe_products)

        }

    # =====================================================
    # PROMOTION CODE RESTRICTIONS
    # =====================================================

    promotion_params = {

        'code': code,

        'active': True,

        'metadata': {

            'guardian_managed': 'true'

        }

    }

    max_redemptions = optional_integer(

        'max_redemptions',

        1,

        1000000

    )

    if max_redemptions is not None:

        promotion_params['max_redemptions'] = (
            max_redemptions
        )

    expires = request.form.get(
        'expires', ''
    ).strip()

    if expires:

        try:

            expiry = datetime.strptime(

                expires,

                '%Y-%m-%d'

            ).replace(

                hour=23,

                minute=59,

                second=59,

                tzinfo=timezone.utc

            )

        except ValueError:

            raise ValueError('Invalid expiration date.')

        if expiry <= datetime.now(timezone.utc):

            raise ValueError(
                'Expiration must be in the future.'
            )

        promotion_params['expires_at'] = int(
            expiry.timestamp()
        )

    restrictions = {}

    if request.form.get('first_time_only') == '1':

        restrictions['first_time_transaction'] = True

    minimum_amount = request.form.get(
        'minimum_amount', ''
    ).strip()

    if minimum_amount:

        minimum = decimal_value('minimum_amount')

        if minimum > Decimal('100000'):

            raise ValueError(
                'Minimum purchase amount is too large.'
            )

        restrictions['minimum_amount'] = int(
            minimum * 100
        )

        restrictions['minimum_amount_currency'] = 'usd'

    if restrictions:

        promotion_params['restrictions'] = restrictions

    customer_id = request.form.get(
        'stripe_customer_id', ''
    ).strip()

    if customer_id:

        account = BillingAccount.query.filter_by(

            stripe_customer_id=customer_id

        ).one_or_none()

        if not account:

            raise ValueError(
                'Stripe customer is not a Guardian billing account.'
            )

        promotion_params['customer'] = customer_id

    return coupon_params, promotion_params


# =========================================================
# PROMOTION DISPLAY HELPERS
# =========================================================

def promotion_date(timestamp):

    if not timestamp:
        return None

    return datetime.fromtimestamp(

        timestamp,

        timezone.utc

    ).strftime('%b %d, %Y')


def promotion_row(promotion, coupon):

    if coupon.get('percent_off') is not None:

        discount = f"{coupon['percent_off']:g}% off"

    elif coupon.get('amount_off') is not None:

        currency = coupon.get('currency', 'usd').upper()

        discount = (
            f"{coupon['amount_off'] / 100:.2f} "
            f"{currency} off"
        )

    else:

        discount = 'Unknown'

    duration = coupon.get('duration')

    if duration == 'once':

        duration_label = 'First payment'

    elif duration == 'forever':

        duration_label = 'Forever'

    elif duration == 'repeating':

        duration_label = (
            f"{coupon.get('duration_in_months')} months"
        )

    else:

        duration_label = 'Unknown'

    expires_at = promotion.get('expires_at')

    expired = bool(
        expires_at
        and expires_at <= datetime.now(
            timezone.utc
        ).timestamp()
    )

    maximum = promotion.get('max_redemptions')

    redeemed = promotion.get('times_redeemed', 0)

    metadata = promotion.get('metadata') or {}

    archived = (
        metadata.get('guardian_archived') == 'true'
    )

    if archived:

        status = 'Archived'

    elif expired:

        status = 'Expired'

    elif maximum is not None and redeemed >= maximum:

        status = 'Exhausted'

    elif not promotion.get('active'):

        status = 'Disabled'

    elif not coupon.get('valid', False):

        status = 'Unavailable'

    else:

        status = 'Active'

    return {

        'id': promotion['id'],

        'code': promotion['code'],

        'name': coupon.get('name') or promotion['code'],

        'discount': discount,

        'duration': duration_label,

        'redeemed': redeemed,

        'maximum': maximum,

        'expires': promotion_date(expires_at),

        'status': status,

        'active': promotion.get('active', False),

        'archived': archived,

        'created': promotion.get('created', 0),

        'managed': (
            metadata.get('guardian_managed') == 'true'
        )

    }

def load_promotion_rows():

    client = stripe_client()

    promotions = client.v1.promotion_codes.list(

        params={

            'limit': 100,

            'expand': [
                'data.promotion.coupon'
            ]

        }

    )

    rows = []

    coupon_cache = {}

    for raw in promotions.auto_paging_iter():

        promotion = stripe_dict(raw)

        details = promotion.get('promotion') or {}

        coupon = details.get('coupon')

        if not coupon:

            coupon = promotion.get('coupon')

        if isinstance(coupon, str):

            if coupon not in coupon_cache:

                try:

                    coupon_cache[coupon] = stripe_dict(

                        client.v1.coupons.retrieve(
                            coupon
                        )

                    )

                except stripe.InvalidRequestError as exc:

                    if exc.code != 'resource_missing':

                        raise

                    coupon_cache[coupon] = {}

            coupon = coupon_cache[coupon]

        if not isinstance(coupon, dict):

            coupon = {}

        rows.append(

            promotion_row(
                promotion,
                coupon
            )

        )

    rows.sort(

        key=lambda row: (
            row['created'],
            row['id']
        ),

        reverse=True

    )

    return rows


# =========================================================
# PROMOTIONS DASHBOARD
# =========================================================

@admin.get('/billing/promotions')
@login_required
@limiter.limit('30 per minute')
def billing_promotions():

    mode = 'unavailable'

    error = None

    all_rows = []

    search = request.args.get(
        'q', ''
    ).strip()[:100]

    status = request.args.get(
        'status', 'all'
    ).strip().lower()

    allowed_statuses = {

        'all',

        'active',

        'disabled',

        'expired',

        'exhausted',

        'unavailable'

    }

    if status not in allowed_statuses:

        status = 'all'

    show_archived = (
        request.args.get('archived') == '1'
    )

    page = max(

        1,

        request.args.get(
            'page',
            1,
            type=int
        )

    )

    per_page = request.args.get(
        'per_page',
        25,
        type=int
    )

    if per_page not in (10, 25, 50, 100):

        per_page = 25

    try:

        mode = require_stripe_configuration()

        all_rows = load_promotion_rows()

    except (stripe.StripeError, ValueError):

        current_app.logger.exception(
            'Unable to retrieve Stripe promotions.'
        )

        error = (
            'Unable to retrieve promotions from Stripe.'
        )

    # =====================================================
    # DASHBOARD STATISTICS
    # =====================================================

    promotion_stats = {

        'total': sum(
            not row['archived']
            for row in all_rows
        ),

        'active': sum(
            row['status'] == 'Active'
            for row in all_rows
        ),

        'disabled': sum(
            row['status'] == 'Disabled'
            for row in all_rows
        ),

        'archived': sum(
            row['archived']
            for row in all_rows
        ),

        'redeemed': sum(
            row['redeemed']
            for row in all_rows
        )

    }

    # =====================================================
    # ARCHIVE FILTER
    # =====================================================

    visible_rows = [

        row

        for row in all_rows

        if row['archived'] == show_archived

    ]

    # =====================================================
    # AUTOCOMPLETE DATA
    # =====================================================

    suggestions = [

        {

            'code': row['code'],

            'name': row['name'],

            'discount': row['discount'],

            'status': row['status']

        }

        for row in visible_rows

    ]

    # =====================================================
    # SEARCH
    # =====================================================

    if search:

        query = search.casefold()

        visible_rows = [

            row

            for row in visible_rows

            if (

                query in row['code'].casefold()

                or query in row['name'].casefold()

            )

        ]

    # =====================================================
    # STATUS FILTER
    # =====================================================

    if status != 'all' and not show_archived:

        visible_rows = [

            row

            for row in visible_rows

            if row['status'].lower() == status

        ]

    # =====================================================
    # PAGINATION
    # =====================================================

    total = len(visible_rows)

    total_pages = max(

        1,

        ceil(total / per_page)

    )

    page = min(page, total_pages)

    start = (page - 1) * per_page

    end = start + per_page

    rows = visible_rows[start:end]

    pagination = {

        'page': page,

        'per_page': per_page,

        'total': total,

        'pages': total_pages,

        'has_prev': page > 1,

        'has_next': page < total_pages,

        'prev_num': page - 1,

        'next_num': page + 1,

        'first': start + 1 if total else 0,

        'last': min(end, total),

        'numbers': list(

            range(

                max(1, page - 2),

                min(total_pages, page + 2) + 1

            )

        )

    }

    return render_template(

        'admin_billing_promotions.html',

        rows=rows,

        error=error,

        stripe_mode=mode,

        search=search,

        status=status,

        promotion_stats=promotion_stats,

        suggestions=suggestions,

        pagination=pagination,

        show_archived=show_archived

    )


# =========================================================
# CREATE PROMOTION
# =========================================================

@admin.route(
    '/billing/promotions/new',
    methods=['GET', 'POST']
)
@login_required
@limiter.limit('15 per minute')
def billing_promotion_new():

    products = available_promotion_products()

    if request.method == 'POST':

        coupon = None

        promotion = None

        try:

            require_stripe_configuration()

            coupon_params, promotion_params = (
                parse_promotion_form()
            )

            client = stripe_client()

            # Check for an existing active code before
            # creating a new coupon.

            existing = client.v1.promotion_codes.list(

                params={

                    'code': promotion_params['code'],

                    'active': True,

                    'limit': 1

                }

            )

            if existing.data:

                raise ValueError(
                    'An active promotion already uses this code.'
                )

            operation_id = secrets.token_hex(16)

            coupon = client.v1.coupons.create(

                params=coupon_params,

                options={

                    'idempotency_key':

                        f'guardian-coupon-{operation_id}'

                }

            )

            promotion_params['promotion'] = {

                'type': 'coupon',

                'coupon': coupon.id

            }

            promotion = client.v1.promotion_codes.create(

                params=promotion_params,

                options={

                    'idempotency_key':

                        f'guardian-promotion-{operation_id}'

                }

            )

            audit(

                f'Billing: Created promotion '
                f'{promotion.code} | '
                f'Promotion: {promotion.id} | '
                f'Coupon: {coupon.id}'

            )

            db.session.commit()

            flash(

                f'Promotion {promotion.code} created.',

                'success'

            )

            return redirect(

                url_for('admin.billing_promotions')

            )

        except ValueError as exc:

            db.session.rollback()

            flash(str(exc), 'error')

        except stripe.StripeError:

            db.session.rollback()

            current_app.logger.exception(
                'Stripe promotion creation failed.'
            )

            if coupon:

                current_app.logger.warning(

                    'Coupon %s may exist without a '
                    'confirmed promotion. Review in Stripe.',

                    coupon.id

                )

            flash(

                'Stripe could not confirm promotion creation. '
                'Check the promotions list before retrying.',

                'error'

            )

        except Exception:

            db.session.rollback()

            current_app.logger.exception(
                'Promotion creation or audit failed.'
            )

            flash(

                'Unable to confirm the operation. '
                'Check Stripe before retrying.',

                'error'

            )

    return render_template(

        'admin_billing_promotion_new.html',

        products=products,

        product_name=product_name

    )


# =========================================================
# DEACTIVATE PROMOTION
# =========================================================

@admin.post('/billing/promotions/<promotion_id>/disable')
@login_required
@limiter.limit('10 per minute')
def billing_promotion_disable(promotion_id):

    if not promotion_id.startswith('promo_'):

        abort(404)

    try:

        require_stripe_configuration()

        client = stripe_client()

        promotion = client.v1.promotion_codes.retrieve(
            promotion_id
        )

        if promotion.active:

            client.v1.promotion_codes.update(

                promotion_id,

                params={
                    'active': False
                }

            )

            audit(

                f'Billing: Disabled promotion '
                f'{promotion.code} | '
                f'Promotion: {promotion.id}'

            )

            db.session.commit()

        flash(

            f'Promotion {promotion.code} disabled.',

            'success'

        )

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Promotion deactivation failed.'
        )

        flash(

            'Unable to confirm promotion deactivation. '
            'Refresh the list to verify its current status.',

            'error'

        )

    return redirect(

        url_for('admin.billing_promotions')

    )

# =========================================================
# ARCHIVE PROMOTION
# =========================================================

@admin.post('/billing/promotions/<promotion_id>/archive')
@login_required
@limiter.limit('10 per minute')
def billing_promotion_archive(promotion_id):

    if not promotion_id.startswith('promo_'):

        abort(404)

    try:

        require_stripe_configuration()

        client = stripe_client()

        promotion = client.v1.promotion_codes.retrieve(
            promotion_id
        )

        client.v1.promotion_codes.update(

            promotion_id,

            params={

                'active': False,

                'metadata': {

                    'guardian_archived': 'true'

                }

            }

        )

        audit(

            f'Billing: Archived promotion '
            f'{promotion.code} | '
            f'Promotion: {promotion.id}'

        )

        db.session.commit()

        flash(

            f'Promotion {promotion.code} archived.',

            'success'

        )

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Promotion archive failed.'
        )

        flash(

            'Unable to confirm promotion archive. '
            'Refresh the list to verify its current status.',

            'error'

        )

    return redirect(

        url_for('admin.billing_promotions')

    )


# =========================================================
# RESTORE ARCHIVED PROMOTION
# =========================================================

@admin.post('/billing/promotions/<promotion_id>/restore')
@login_required
@limiter.limit('10 per minute')
def billing_promotion_restore(promotion_id):

    if not promotion_id.startswith('promo_'):

        abort(404)

    try:

        require_stripe_configuration()

        client = stripe_client()

        promotion = client.v1.promotion_codes.retrieve(
            promotion_id
        )

        client.v1.promotion_codes.update(

            promotion_id,

            params={

                'metadata': {

                    'guardian_archived': ''

                }

            }

        )

        audit(

            f'Billing: Restored archived promotion '
            f'{promotion.code} | '
            f'Promotion: {promotion.id}'

        )

        db.session.commit()

        flash(

            f'Promotion {promotion.code} restored '
            f'to the promotions list.',

            'success'

        )

    except Exception:

        db.session.rollback()

        current_app.logger.exception(
            'Promotion restore failed.'
        )

        flash(

            'Unable to confirm promotion restoration.',

            'error'

        )

    return redirect(

        url_for(

            'admin.billing_promotions',

            archived='1'

        )

    )

