
"""Guardian Development billing foundation."""

import os

from datetime import datetime, timezone

from management import db


# =========================================================
# CONFIGURATION
# =========================================================

def now():

    return datetime.now(
        timezone.utc
    ).replace(tzinfo=None)


def billing_enabled():

    return os.getenv(
        'STRIPE_BILLING_ENABLED',
        'false'
    ).strip().lower() in (
        'true',
        '1',
        'yes'
    )


def stripe_client():

    import stripe

    secret_key = os.getenv(
        'STRIPE_SECRET_KEY',
        ''
    ).strip()

    if not secret_key:

        raise RuntimeError(
            'Stripe secret key is not configured.'
        )

    return stripe.StripeClient(secret_key)


def reconciliation_interval():

    return max(
        60,
        int(
            os.getenv(
                'STRIPE_RECONCILIATION_INTERVAL',
                '900'
            )
        )
    )


def grace_period_hours():

    return max(
        0,
        int(
            os.getenv(
                'STRIPE_GRACE_PERIOD_HOURS',
                '72'
            )
        )
    )


# =========================================================
# BILLING ACCOUNTS
# =========================================================

class BillingAccount(db.Model):

    __tablename__ = 'guardian_billing_account'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    customer_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        unique=True,
        index=True
    )

    company_id = db.Column(
        db.String(32),
        db.ForeignKey('customer_company.id'),
        unique=True,
        index=True
    )

    stripe_customer_id = db.Column(
        db.String(255),
        unique=True,
        index=True
    )

    billing_email = db.Column(
        db.String(254)
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )

    __table_args__ = (

        db.CheckConstraint(
            '(customer_id IS NULL) <> '
            '(company_id IS NULL)',
            name='ck_billing_account_holder'
        ),

    )

    @property
    def account_type(self):

        return (
            'company'
            if self.company_id
            else 'personal'
        )


# =========================================================
# PRODUCT PRICING
# =========================================================

class BillingPrice(db.Model):

    __tablename__ = 'guardian_billing_price'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    product = db.Column(
        db.String(80),
        db.ForeignKey('product.slug'),
        nullable=False,
        index=True
    )

    name = db.Column(
        db.String(150),
        nullable=False
    )

    stripe_product_id = db.Column(
        db.String(255),
        index=True
    )

    stripe_price_id = db.Column(
        db.String(255),
        unique=True,
        index=True
    )

    currency = db.Column(
        db.String(3),
        nullable=False,
        default='usd'
    )

    amount = db.Column(
        db.Integer,
        nullable=False
    )

    billing_type = db.Column(
        db.String(20),
        nullable=False,
        default='subscription'
    )

    interval = db.Column(
        db.String(20)
    )

    interval_count = db.Column(
        db.Integer,
        nullable=False,
        default=1
    )

    audience = db.Column(
        db.String(20),
        nullable=False,
        default='both'
    )

    seat_based = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    minimum_seats = db.Column(
        db.Integer,
        nullable=False,
        default=1
    )

    maximum_seats = db.Column(
        db.Integer,
        nullable=False,
        default=100
    )

    active = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    visible = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )

    __table_args__ = (

        db.CheckConstraint(
            'amount >= 0',
            name='ck_billing_price_amount'
        ),

        db.CheckConstraint(
            "billing_type IN "
            "('free', 'subscription', 'one_time')",
            name='ck_billing_price_type'
        ),

        db.CheckConstraint(
            "audience IN "
            "('personal', 'company', 'both')",
            name='ck_billing_price_audience'
        ),

        db.CheckConstraint(
            "interval IS NULL OR "
            "interval IN ('month', 'year')",
            name='ck_billing_price_interval'
        ),

        db.CheckConstraint(
            'interval_count >= 1',
            name='ck_billing_price_interval_count'
        ),

        db.CheckConstraint(
            'minimum_seats >= 1 AND '
            'maximum_seats >= minimum_seats AND '
            'maximum_seats <= 100000',
            name='ck_billing_price_seats'
        ),

        db.CheckConstraint(
            "billing_type <> 'subscription' OR "
            "interval IS NOT NULL",
            name='ck_billing_price_recurring'
        ),

        db.CheckConstraint(
            "billing_type = 'subscription' OR "
            "interval IS NULL",
            name='ck_billing_price_nonrecurring'
        ),

        db.CheckConstraint(
            "billing_type <> 'free' OR amount = 0",
            name='ck_billing_price_free'
        ),

        db.CheckConstraint(
            "billing_type = 'free' OR amount > 0",
            name='ck_billing_price_paid'
        ),

    )


# =========================================================
# SUBSCRIPTIONS
# =========================================================

class BillingSubscription(db.Model):

    __tablename__ = 'guardian_billing_subscription'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    billing_account_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_billing_account.id'),
        nullable=False,
        index=True
    )

    stripe_subscription_id = db.Column(
        db.String(255),
        nullable=False,
        unique=True,
        index=True
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default='incomplete',
        index=True
    )

    current_period_start = db.Column(
        db.DateTime
    )

    current_period_end = db.Column(
        db.DateTime
    )

    cancel_at_period_end = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    cancel_at = db.Column(
        db.DateTime
    )

    canceled_at = db.Column(
        db.DateTime
    )

    ended_at = db.Column(
        db.DateTime
    )

    payment_failed_at = db.Column(
        db.DateTime
    )

    grace_until = db.Column(
        db.DateTime
    )

    last_invoice_id = db.Column(
        db.String(255)
    )

    last_synced = db.Column(
        db.DateTime,
        index=True
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )


# =========================================================
# SUBSCRIPTION ITEMS
# =========================================================

class BillingSubscriptionItem(db.Model):

    __tablename__ = 'guardian_billing_subscription_item'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    subscription_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'guardian_billing_subscription.id'
        ),
        nullable=False,
        index=True
    )

    billing_price_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_billing_price.id'),
        nullable=False,
        index=True
    )

    license_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_license.id'),
        unique=True,
        index=True
    )

    stripe_item_id = db.Column(
        db.String(255),
        nullable=False,
        unique=True
    )

    quantity = db.Column(
        db.Integer,
        nullable=False,
        default=1
    )

    current_period_start = db.Column(
        db.DateTime
    )

    current_period_end = db.Column(
        db.DateTime
    )

    paid_through = db.Column(
        db.DateTime
    )

    active = db.Column(
        db.Boolean,
        nullable=False,
        default=True
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )

    __table_args__ = (

        db.CheckConstraint(
            'quantity >= 1 AND quantity <= 100000',
            name='ck_subscription_item_quantity'
        ),

    )


# =========================================================
# CHECKOUT TRACKING
# =========================================================

class BillingCheckout(db.Model):

    __tablename__ = 'guardian_billing_checkout'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    billing_account_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_billing_account.id'),
        nullable=False,
        index=True
    )

    billing_price_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_billing_price.id'),
        nullable=False,
        index=True
    )

    initiated_by = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False
    )

    stripe_session_id = db.Column(
        db.String(255),
        unique=True,
        index=True
    )

    stripe_payment_intent_id = db.Column(
        db.String(255),
        unique=True,
        index=True
    )

    stripe_subscription_id = db.Column(
        db.String(255),
        index=True
    )

    license_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_license.id'),
        index=True
    )

    idempotency_key = db.Column(
        db.String(255),
        nullable=False,
        unique=True
    )

    quantity = db.Column(
        db.Integer,
        nullable=False,
        default=1
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default='pending',
        index=True
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    expires = db.Column(
        db.DateTime
    )

    completed = db.Column(
        db.DateTime
    )

    __table_args__ = (

        db.CheckConstraint(
            'quantity >= 1 AND quantity <= 100000',
            name='ck_billing_checkout_quantity'
        ),

    )


# =========================================================
# WEBHOOK EVENT TRACKING
# =========================================================

class BillingWebhookEvent(db.Model):

    __tablename__ = 'guardian_billing_webhook_event'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    stripe_event_id = db.Column(
        db.String(255),
        nullable=False,
        unique=True,
        index=True
    )

    event_type = db.Column(
        db.String(120),
        nullable=False,
        index=True
    )

    object_id = db.Column(
        db.String(255),
        index=True
    )

    stripe_created = db.Column(
        db.DateTime
    )

    livemode = db.Column(
        db.Boolean,
        nullable=False,
        default=False
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default='pending',
        index=True
    )

    attempts = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    last_error = db.Column(
        db.Text
    )

    received = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    last_attempt = db.Column(
        db.DateTime
    )

    processed = db.Column(
        db.DateTime
    )

    __table_args__ = (

        db.CheckConstraint(
            "status IN "
            "('pending', 'processing', "
            "'processed', 'failed', 'ignored')",
            name='ck_billing_webhook_status'
        ),

    )


# =========================================================
# COMPANY SUBSCRIPTION SEAT CHANGES
# =========================================================

class BillingSeatChange(db.Model):

    __tablename__ = 'guardian_billing_seat_change'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    subscription_item_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'guardian_billing_subscription_item.id'
        ),
        nullable=False,
        index=True
    )

    initiated_by = db.Column(
        db.String(32),
        db.ForeignKey('customer_account.id'),
        nullable=False,
        index=True
    )

    previous_quantity = db.Column(
        db.Integer,
        nullable=False
    )

    requested_quantity = db.Column(
        db.Integer,
        nullable=False
    )

    direction = db.Column(
        db.String(20),
        nullable=False
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default='pending',
        index=True
    )

    currency = db.Column(
        db.String(3),
        nullable=False,
        default='usd'
    )

    estimated_amount = db.Column(
        db.Integer
    )

    amount_paid = db.Column(
        db.Integer
    )

    proration_date = db.Column(
        db.DateTime
    )

    stripe_invoice_id = db.Column(
        db.String(255),
        unique=True,
        index=True
    )

    stripe_payment_intent_id = db.Column(
        db.String(255),
        unique=True,
        index=True
    )

    idempotency_key = db.Column(
        db.String(255),
        nullable=False,
        unique=True
    )

    last_error = db.Column(
        db.Text
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )

    expires = db.Column(
        db.DateTime
    )

    completed = db.Column(
        db.DateTime
    )

    __table_args__ = (

        db.CheckConstraint(
            'previous_quantity >= 1 '
            'AND previous_quantity <= 100000',
            name='ck_seat_change_previous_quantity'
        ),

        db.CheckConstraint(
            'requested_quantity >= 1 '
            'AND requested_quantity <= 100000',
            name='ck_seat_change_requested_quantity'
        ),

        db.CheckConstraint(
            '('
            "direction = 'increase' "
            'AND requested_quantity > previous_quantity'
            ') OR ('
            "direction = 'decrease' "
            'AND requested_quantity < previous_quantity'
            ')',
            name='ck_seat_change_direction'
        ),

        db.CheckConstraint(
            "status IN ("
            "'pending', "
            "'processing', "
            "'awaiting_payment', "
            "'completed', "
            "'failed', "
            "'expired', "
            "'canceled', "
            "'requires_review'"
            ")",
            name='ck_seat_change_status'
        ),

        db.CheckConstraint(
            'estimated_amount IS NULL '
            'OR estimated_amount >= 0',
            name='ck_seat_change_estimated_amount'
        ),

        db.CheckConstraint(
            'amount_paid IS NULL '
            'OR amount_paid >= 0',
            name='ck_seat_change_amount_paid'
        ),

        db.Index(
            'uq_active_subscription_seat_change',
            'subscription_item_id',
            unique=True,
            postgresql_where=db.text(
                "status IN ("
                "'pending', "
                "'processing', "
                "'awaiting_payment', "
                "'requires_review'"
                ")"
            )
        ),

    )

    @property
    def quantity_difference(self):

        return (
            self.requested_quantity
            - self.previous_quantity
        )

    @property
    def pending(self):

        return self.status in (

            'pending',

            'processing',

            'awaiting_payment',

            'requires_review'

        )


# =========================================================
# STRIPE EVENT DISCOVERY CHECKPOINT
# =========================================================

class BillingEventCheckpoint(db.Model):

    __tablename__ = 'guardian_billing_event_checkpoint'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    name = db.Column(
        db.String(100),
        nullable=False,
        unique=True
    )

    last_scanned_at = db.Column(
        db.DateTime,
        nullable=False
    )

    last_success_at = db.Column(
        db.DateTime
    )

    last_error = db.Column(
        db.Text
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )


# =========================================================
# BILLING FINANCIAL RESTRICTIONS
# =========================================================

class BillingFinancialRestriction(db.Model):

    __tablename__ = 'guardian_billing_financial_restriction'

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    billing_account_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_billing_account.id'),
        nullable=False,
        index=True
    )

    license_id = db.Column(
        db.Integer,
        db.ForeignKey('guardian_license.id'),
        nullable=False,
        index=True
    )

    subscription_item_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'guardian_billing_subscription_item.id'
        ),
        nullable=True,
        index=True
    )

    stripe_charge_id = db.Column(
        db.String(255),
        nullable=False,
        index=True
    )

    stripe_invoice_id = db.Column(
        db.String(255),
        nullable=True,
        index=True
    )

    stripe_payment_intent_id = db.Column(
        db.String(255),
        nullable=True,
        index=True
    )

    stripe_object_id = db.Column(
        db.String(255),
        nullable=False,
        unique=True
    )

    restriction_type = db.Column(
        db.String(30),
        nullable=False
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default='requires_review',
        index=True
    )

    amount = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    currency = db.Column(
        db.String(3),
        nullable=False,
        default='usd'
    )

    reason = db.Column(
        db.Text,
        nullable=True
    )

    coverage_start = db.Column(
        db.DateTime,
        nullable=True
    )

    coverage_end = db.Column(
        db.DateTime,
        nullable=True
    )

    created = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    updated = db.Column(
        db.DateTime,
        nullable=False,
        default=now,
        onupdate=now
    )

    resolved = db.Column(
        db.DateTime,
        nullable=True
    )

    __table_args__ = (

        db.CheckConstraint(

            "restriction_type IN ('refund', 'dispute')",

            name='ck_billing_financial_restriction_type'

        ),

        db.CheckConstraint(

            "status IN ("
            "'requires_review', "
            "'active', "
            "'released', "
            "'permanent'"
            ")",

            name='ck_billing_financial_restriction_status'

        ),

        db.CheckConstraint(

            'amount >= 0',

            name='ck_billing_financial_restriction_amount'

        ),

        db.CheckConstraint(

            'coverage_start IS NULL '
            'OR coverage_end IS NULL '
            'OR coverage_end > coverage_start',

            name='ck_billing_financial_coverage'

        )

    )

# =========================================================
# SUBSCRIPTION REVENUE ESTIMATES
# =========================================================

class BillingRevenueEstimate(db.Model):

    __tablename__ = 'guardian_billing_revenue_estimate'

    subscription_item_id = db.Column(
        db.Integer,
        db.ForeignKey(
            'guardian_billing_subscription_item.id',
            ondelete='CASCADE'
        ),
        primary_key=True
    )

    currency = db.Column(
        db.String(3),
        nullable=False,
        default='usd'
    )

    gross_amount = db.Column(
        db.Integer,
        nullable=False
    )

    discount_amount = db.Column(
        db.Integer,
        nullable=False,
        default=0
    )

    net_amount = db.Column(
        db.Integer,
        nullable=False
    )

    quantity = db.Column(
        db.Integer,
        nullable=False
    )

    renewal_at = db.Column(
        db.DateTime,
        nullable=True
    )

    synchronized_at = db.Column(
        db.DateTime,
        nullable=False,
        default=now
    )

    __table_args__ = (

        db.CheckConstraint(
            'gross_amount >= 0',
            name='ck_revenue_gross_positive'
        ),

        db.CheckConstraint(
            'discount_amount >= 0',
            name='ck_revenue_discount_positive'
        ),

        db.CheckConstraint(
            'net_amount >= 0',
            name='ck_revenue_net_positive'
        ),

        db.CheckConstraint(
            'gross_amount = net_amount + discount_amount',
            name='ck_revenue_amount_balance'
        ),

        db.CheckConstraint(
            'quantity >= 1',
            name='ck_revenue_quantity_positive'
        )

    )