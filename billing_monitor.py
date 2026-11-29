
"""Guardian Development billing administration monitoring."""

from flask import (
    render_template,
    request,
    abort
)

from flask_login import login_required

from sqlalchemy import or_, func

from management import db, admin, limiter

from accounts import Customer, Company

from billing import (
    BillingAccount,
    BillingPrice,
    BillingSubscription,
    BillingSubscriptionItem,
    BillingCheckout,
    BillingWebhookEvent,
    BillingFinancialRestriction
)

from licensing import License

from datetime import timedelta
from decimal import Decimal

from billing import (
    BillingRevenueEstimate,
    reconciliation_interval,
    now
)


# =========================================================
# CONFIGURATION
# =========================================================

PAGE_SIZE = 25


# =========================================================
# HELPERS
# =========================================================

def search_pattern(value):

    value = (
        value.replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )

    return f'%{value}%'


def search_values():

    return (
        request.args.get('q', '').strip()[:150],
        request.args.get('status', '').strip()[:30],
        max(1, request.args.get('page', 1, type=int))
    )


def paginate(query, page):

    return query.paginate(
        page=page,
        per_page=PAGE_SIZE,
        error_out=False
    )


def account_name(account):

    if not account:
        return 'Unknown account'

    if account.customer_id:

        customer = db.session.get(
            Customer,
            account.customer_id
        )

        if customer:
            return customer.name

    if account.company_id:

        company = db.session.get(
            Company,
            account.company_id
        )

        if company:
            return company.name

    return 'Unknown account'


def account_details(account):

    if not account:

        return {
            'name': 'Unknown account',
            'email': None,
            'type': 'Unknown',
            'customer_id': None,
            'company_id': None
        }

    return {

        'name': account_name(account),

        'email': account.billing_email,

        'type': (
            'Company'
            if account.company_id
            else 'Personal'
        ),

        'customer_id': account.customer_id,

        'company_id': account.company_id

    }


# =========================================================
# BILLING STATISTICS
# =========================================================

def billing_statistics():

    active_subscriptions = (
        BillingSubscription.query
        .filter_by(status='active')
        .count()
    )

    past_due_subscriptions = (
        BillingSubscription.query
        .filter_by(status='past_due')
        .count()
    )

    pending_checkouts = (
        BillingCheckout.query
        .filter(
            BillingCheckout.status.in_(
                (
                    'pending',
                    'open',
                    'awaiting_payment'
                )
            )
        )
        .count()
    )

    failed_events = (
        BillingWebhookEvent.query
        .filter_by(status='failed')
        .count()
    )

    processed_events = (
        BillingWebhookEvent.query
        .filter_by(status='processed')
        .count()
    )

    # =====================================================
    # RECURRING REVENUE
    # =====================================================

    recurring_items = (

        db.session.query(

            BillingSubscriptionItem,

            BillingPrice,

            BillingRevenueEstimate

        )

        .join(

            BillingSubscription,

            BillingSubscription.id
            == BillingSubscriptionItem.subscription_id

        )

        .join(

            BillingPrice,

            BillingPrice.id
            == BillingSubscriptionItem.billing_price_id

        )

        .outerjoin(

            BillingRevenueEstimate,

            BillingRevenueEstimate.subscription_item_id
            == BillingSubscriptionItem.id

        )

        .filter(

            BillingSubscription.status == 'active',

            BillingSubscriptionItem.active.is_(True),

            BillingSubscription.cancel_at_period_end.is_(
                False
            ),

            BillingSubscription.cancel_at.is_(None),

            BillingPrice.billing_type == 'subscription',

            BillingPrice.currency == 'usd'

        )

        .all()

    )

    gross_mrr = Decimal('0')

    discount_mrr = Decimal('0')

    net_mrr = Decimal('0')

    synchronized_items = 0

    pending_revenue_items = 0

    stale_revenue_items = 0

    cutoff = now() - timedelta(

        seconds=reconciliation_interval() * 2

    )

    # =====================================================
    # NORMALIZE BILLING INTERVALS
    # =====================================================

    for item, price, estimate in recurring_items:

        interval_count = max(

            1,

            price.interval_count or 1

        )

        if price.interval == 'month':

            divisor = Decimal(interval_count)

        elif price.interval == 'year':

            divisor = Decimal(
                12 * interval_count
            )

        else:

            continue

        base_amount = (

            Decimal(price.amount)
            * item.quantity

        )

        gross_mrr += base_amount / divisor

        # =================================================
        # VALIDATE STORED REVENUE ESTIMATE
        # =================================================

        if (

            not estimate

            or estimate.quantity != item.quantity

            or estimate.currency != price.currency

            or estimate.gross_amount != base_amount

            or estimate.renewal_at != item.current_period_end

        ):

            pending_revenue_items += 1

            continue

        if estimate.synchronized_at < cutoff:

            stale_revenue_items += 1

            continue

        # =================================================
        # DISCOUNTED REVENUE
        # =================================================

        discount_mrr += (

            Decimal(estimate.discount_amount)
            / divisor

        )

        net_mrr += (

            Decimal(estimate.net_amount)
            / divisor

        )

        synchronized_items += 1

    # =====================================================
    # REVENUE COMPLETENESS
    # =====================================================

    revenue_complete = (

        pending_revenue_items == 0

        and stale_revenue_items == 0

    )

    gross_mrr = round(

        gross_mrr / Decimal('100'),

        2

    )

    discount_mrr = round(

        discount_mrr / Decimal('100'),

        2

    )

    net_mrr = round(

        net_mrr / Decimal('100'),

        2

    )

    return {

        'active_subscriptions': active_subscriptions,

        'past_due_subscriptions': past_due_subscriptions,

        'pending_checkouts': pending_checkouts,

        'failed_events': failed_events,

        'processed_events': processed_events,

        'gross_mrr': gross_mrr,

        'discount_mrr': discount_mrr,

        'net_mrr': net_mrr,

        # Preserve compatibility with existing templates.
        'mrr': gross_mrr,

        'revenue_complete': revenue_complete,

        'synchronized_revenue_items': synchronized_items,

        'pending_revenue_items': pending_revenue_items,

        'stale_revenue_items': stale_revenue_items,

        'total_revenue_items': (

            synchronized_items

            + pending_revenue_items

            + stale_revenue_items

        )

    }


# =========================================================
# SUBSCRIPTIONS
# =========================================================

@admin.get('/billing/subscriptions')
@login_required
@limiter.limit('120 per minute')
def billing_subscriptions():

    search, status, page = search_values()

    query = (
        BillingSubscription.query
        .join(
            BillingAccount,
            BillingAccount.id
            == BillingSubscription.billing_account_id
        )
        .outerjoin(
            Customer,
            Customer.id == BillingAccount.customer_id
        )
        .outerjoin(
            Company,
            Company.id == BillingAccount.company_id
        )
    )

    statuses = (

        'active',

        'trialing',

        'past_due',

        'unpaid',

        'incomplete',

        'incomplete_expired',

        'canceled',

        'paused'

    )

    if status in statuses:

        query = query.filter(
            BillingSubscription.status == status
        )

    if search:

        pattern = search_pattern(search)

        query = query.filter(

            or_(

                BillingSubscription.stripe_subscription_id
                .ilike(pattern, escape='\\'),

                BillingAccount.billing_email
                .ilike(pattern, escape='\\'),

                Customer.name
                .ilike(pattern, escape='\\'),

                Customer.username
                .ilike(pattern, escape='\\'),

                Company.name
                .ilike(pattern, escape='\\')

            )

        )

    pagination = paginate(

        query.order_by(
            BillingSubscription.created.desc(),
            BillingSubscription.id.desc()
        ),

        page

    )

    rows = []

    for subscription in pagination.items:

        account = db.session.get(
            BillingAccount,
            subscription.billing_account_id
        )

        items = (
            BillingSubscriptionItem.query
            .filter_by(
                subscription_id=subscription.id
            )
            .all()
        )

        products = []

        for item in items:

            price = db.session.get(
                BillingPrice,
                item.billing_price_id
            )

            if price:

                products.append(price.product)

        rows.append({

            'subscription': subscription,

            'account': account_details(account),

            'products': ', '.join(
                sorted(set(products))
            ) or '—'

        })

    return render_template(

        'admin_billing_subscriptions.html',

        rows=rows,

        pagination=pagination,

        search=search,

        status=status,

        statuses=statuses,

        stats=billing_statistics()

    )


# =========================================================
# SUBSCRIPTION DETAILS
# =========================================================

@admin.get('/billing/subscriptions/<int:subscription_id>')
@login_required
def billing_subscription_detail(subscription_id):

    subscription = db.get_or_404(
        BillingSubscription,
        subscription_id
    )

    account = db.session.get(
        BillingAccount,
        subscription.billing_account_id
    )

    items = (
        BillingSubscriptionItem.query
        .filter_by(
            subscription_id=subscription.id
        )
        .order_by(
            BillingSubscriptionItem.id.asc()
        )
        .all()
    )

    rows = []

    for item in items:

        price = db.session.get(
            BillingPrice,
            item.billing_price_id
        )

        license = (

            db.session.get(
                License,
                item.license_id
            )

            if item.license_id
            else None

        )

        rows.append({

            'item': item,

            'price': price,

            'license': license

        })

    checkouts = (
        BillingCheckout.query
        .filter_by(
            stripe_subscription_id=(
                subscription.stripe_subscription_id
            )
        )
        .order_by(
            BillingCheckout.created.desc()
        )
        .limit(50)
        .all()
    )

    return render_template(

        'admin_billing_subscription_detail.html',

        subscription=subscription,

        account=account_details(account),

        billing_account=account,

        rows=rows,

        checkouts=checkouts

    )


# =========================================================
# CHECKOUT SESSIONS
# =========================================================

@admin.get('/billing/checkouts')
@login_required
@limiter.limit('120 per minute')
def billing_checkouts():

    search, status, page = search_values()

    query = (
        BillingCheckout.query
        .join(
            BillingAccount,
            BillingAccount.id
            == BillingCheckout.billing_account_id
        )
        .join(
            BillingPrice,
            BillingPrice.id
            == BillingCheckout.billing_price_id
        )
        .outerjoin(
            Customer,
            Customer.id == BillingAccount.customer_id
        )
        .outerjoin(
            Company,
            Company.id == BillingAccount.company_id
        )
    )

    statuses = (

        'pending',

        'open',

        'awaiting_payment',

        'completed',

        'expired',

        'failed'

    )

    if status in statuses:

        query = query.filter(
            BillingCheckout.status == status
        )

    if search:

        pattern = search_pattern(search)

        conditions = [

            BillingCheckout.stripe_session_id
            .ilike(pattern, escape='\\'),

            BillingCheckout.stripe_subscription_id
            .ilike(pattern, escape='\\'),

            BillingAccount.billing_email
            .ilike(pattern, escape='\\'),

            BillingPrice.product
            .ilike(pattern, escape='\\'),

            Customer.name
            .ilike(pattern, escape='\\'),

            Company.name
            .ilike(pattern, escape='\\')

        ]

        if search.isdigit() and len(search) <= 9:

            conditions.append(
                BillingCheckout.id == int(search)
            )

        query = query.filter(
            or_(*conditions)
        )

    pagination = paginate(

        query.order_by(
            BillingCheckout.created.desc(),
            BillingCheckout.id.desc()
        ),

        page

    )

    rows = []

    for checkout in pagination.items:

        account = db.session.get(
            BillingAccount,
            checkout.billing_account_id
        )

        price = db.session.get(
            BillingPrice,
            checkout.billing_price_id
        )

        rows.append({

            'checkout': checkout,

            'account': account_details(account),

            'price': price

        })

    return render_template(

        'admin_billing_checkouts.html',

        rows=rows,

        pagination=pagination,

        search=search,

        status=status,

        statuses=statuses,

        stats=billing_statistics()

    )


# =========================================================
# WEBHOOK EVENTS
# =========================================================

@admin.get('/billing/events')
@login_required
@limiter.limit('120 per minute')
def billing_events():

    search, status, page = search_values()

    query = BillingWebhookEvent.query

    statuses = (

        'pending',

        'processing',

        'processed',

        'failed',

        'ignored'

    )

    if status in statuses:

        query = query.filter(
            BillingWebhookEvent.status == status
        )

    if search:

        pattern = search_pattern(search)

        query = query.filter(

            or_(

                BillingWebhookEvent.stripe_event_id
                .ilike(pattern, escape='\\'),

                BillingWebhookEvent.event_type
                .ilike(pattern, escape='\\'),

                BillingWebhookEvent.object_id
                .ilike(pattern, escape='\\')

            )

        )

    pagination = paginate(

        query.order_by(
            BillingWebhookEvent.received.desc(),
            BillingWebhookEvent.id.desc()
        ),

        page

    )

    return render_template(

        'admin_billing_events.html',

        events=pagination.items,

        pagination=pagination,

        search=search,

        status=status,

        statuses=statuses,

        stats=billing_statistics()

    )


# =========================================================
# WEBHOOK EVENT DETAILS
# =========================================================

@admin.get('/billing/events/<int:event_id>')
@login_required
def billing_event_detail(event_id):

    event = db.get_or_404(
        BillingWebhookEvent,
        event_id
    )

    return render_template(

        'admin_billing_event_detail.html',

        event=event

    )


# =========================================================
# FINANCIAL ACTIVITY
# =========================================================

@admin.get('/billing/financial')
@login_required
def billing_financial_activity():

    search = request.args.get(
        'q',
        ''
    ).strip()[:150]

    status = request.args.get(
        'status',
        ''
    ).strip()

    restriction_type = request.args.get(
        'type',
        ''
    ).strip()

    page = max(

        1,

        request.args.get(
            'page',
            1,
            type=int
        )

    )

    valid_statuses = (

        'requires_review',

        'active',

        'released',

        'permanent'

    )

    valid_types = (

        'refund',

        'dispute'

    )

    query = BillingFinancialRestriction.query

    if status in valid_statuses:

        query = query.filter_by(
            status=status
        )

    if restriction_type in valid_types:

        query = query.filter_by(
            restriction_type=restriction_type
        )

    if search:

        pattern = search_pattern(search)

        query = query.filter(

            or_(

                BillingFinancialRestriction.stripe_charge_id.ilike(
                    pattern
                ),

                BillingFinancialRestriction.stripe_invoice_id.ilike(
                    pattern
                ),

                BillingFinancialRestriction.stripe_object_id.ilike(
                    pattern
                ),

                BillingFinancialRestriction.reason.ilike(
                    pattern
                )

            )

        )

    pagination = query.order_by(

        BillingFinancialRestriction.updated.desc(),

        BillingFinancialRestriction.id.desc()

    ).paginate(

        page=page,

        per_page=25,

        error_out=False

    )

    rows = []

    for restriction in pagination.items:

        account = db.session.get(

            BillingAccount,

            restriction.billing_account_id

        )

        license = db.session.get(

            License,

            restriction.license_id

        )

        rows.append({

            'restriction': restriction,

            'account_name': account_name(account),

            'account_type': (

                account.account_type

                if account

                else 'unknown'

            ),

            'product': (

                license.product

                if license

                else 'Unknown'

            )

        })

    counts = dict(

        db.session.query(

            BillingFinancialRestriction.status,

            func.count(
                BillingFinancialRestriction.id
            )

        ).group_by(

            BillingFinancialRestriction.status

        ).all()

    )

    return render_template(

        'admin_billing_financial.html',

        rows=rows,

        pagination=pagination,

        counts=counts,

        search=search,

        status=status,

        restriction_type=restriction_type

    )
