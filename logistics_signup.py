"""Product-specific purchase entry points. All money and entitlements remain in existing billing handlers."""
import time
from flask import (g, session, request, redirect, url_for, render_template,
                   abort, current_app, make_response)
from accounts import accounts, Company, account_available
from management import db, limiter
from billing import BillingAccount, BillingPrice, BillingCheckout
from billing_checkout import customer_available_plans
from company_billing import company_available_plans, company_payment_processing_ready
from application_entitlement import application_entitled, entitlement_message
from licensing import License, now

PRODUCTS = {"enroute": ("EnRoute", "https://enroute.guardiandevelopment.net"),
            "entrak": ("EnTrak", "https://entrak.guardiandevelopment.net"),
            "tsp": ("TSP", "https://www.guardiandevelopment.net")}
PERSONAL_PRODUCTS = {"enroute", "tsp"}
CONTEXT = "logistics_checkout_context"
LOGIN = "logistics_browser_login"
TTL = 2 * 60 * 60

def app_url(product, event="resume"):
    if product not in PRODUCTS or event not in ("resume", "subscribed", "cancelled", "restart", "denied"):
        raise ValueError("Invalid application return")
    if product == "tsp":
        # Desktop client treats this as a navigation hint only. No token or
        # entitlement is conveyed; the SDK must authorize with Guardian again.
        return PRODUCTS[product][1] + "/account/subscribe/tsp?desktop_event=" + event
    return PRODUCTS[product][1] + "/account.html#guardian_" + event + "=1"

def safe_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

def valid_context(product, user):
    ctx = (session.get(CONTEXT) or {}).get(product)
    if (not user or not isinstance(ctx, dict) or ctx.get("user") != str(user.id)
            or time.time() - ctx.get("at", 0) > TTL):
        return None
    return ctx

def remember(product, user, browser=False, code=None):
    contexts = dict(session.get(CONTEXT) or {})
    contexts[product] = {"user": str(user.id), "at": int(time.time()),
                         "browser": bool(browser), "code": code or ""}
    session[CONTEXT] = contexts

def begin_signup(product, user, browser=False, code=None):
    remember(product, user, browser, code)
    return safe_response(redirect(url_for("accounts.logistics_subscribe", product=product), 303))

def continue_browser_login():
    ctx = session.pop(LOGIN, None)
    if not isinstance(ctx, dict) or ctx.get("product") not in PRODUCTS:
        return None
    if time.time() - ctx.get("at", 0) > TTL:
        return None
    from application_licensing import ApplicationAuthorization
    auth = ApplicationAuthorization.query.filter_by(user_code=ctx["code"], product=ctx["product"], status="pending").first()
    if not auth or auth.expired:
        return safe_response(redirect(app_url(ctx["product"], "restart"), 303))
    # Authorization still validates the code and does not approve on GET.
    return safe_response(redirect(url_for("accounts.application_authorize", code=ctx["code"], browser=1), 303))

def legal_return(user):
    product = session.pop("logistics_legal_return", None)
    if product in PRODUCTS and valid_context(product, user):
        return redirect(url_for("accounts.logistics_subscribe", product=product), 303)
    return None

def purchase_scope(user, product):
    if not account_available(user):
        return False
    if product in PERSONAL_PRODUCTS:
        return not user.company_id
    return product == "entrak" and bool(user.company_id) and user.role == "owner"

def existing_usable_or_restricted_grant(user, product):
    # A live (even suspended or billing-restricted) grant is not a reason to sell another license.
    products = (product, None) if product == "tsp" else (product,)
    for slug in products:
        grants = License.query.filter_by(product=slug, revoked=False)
        if product in PERSONAL_PRODUCTS:
            grants = grants.filter_by(customer_id=user.id, company_id=None)
        else:
            grants = grants.filter_by(company_id=user.company_id, customer_id=None)
        if any(lic.expires is None or lic.expires > now() or lic.suspended for lic in grants.all()):
            return True
    return False

def checkout_context(user, price, product):
    """Validate the opt-in marker in an existing CSRF-protected checkout POST."""
    marker = request.form.get("app_signup", "")
    if not marker:
        return False
    if (marker != product or price.product != product or not valid_context(product, user)
            or not purchase_scope(user, product) or application_entitled(user, product)
            or existing_usable_or_restricted_grant(user, product)):
        abort(403)
    return True

def mark_checkout(product, user, checkout):
    ctx = valid_context(product, user)
    if not ctx:
        return
    contexts = dict(session.get(CONTEXT) or {})
    contexts[product] = {**ctx, "checkout_id": checkout.id}
    session[CONTEXT] = contexts

def checkout_return(product):
    return url_for("accounts.logistics_subscribe", product=product)

def continuation(product, user):
    ctx = valid_context(product, user)
    if ctx and ctx["browser"]:
        return app_url(product, "subscribed"), True
    if ctx and ctx["code"]:
        return url_for("accounts.application_authorize", code=ctx["code"]), False
    if product == "tsp":
        return url_for("accounts.dashboard"), False
    return PRODUCTS[product][1], False

@accounts.get("/subscribe/<product>")
@limiter.limit("30 per minute")
def logistics_subscribe(product):
    if product not in PRODUCTS:
        abort(404)
    user = g.customer
    if not user or request.args.get("switch") == "1":
        # Preserve only the validated continuation; the new account is checked independently.
        old = valid_context(product, user) or {}
        session.pop(LOGIN, None)
        session.pop("enroute_sso_ticket", None)
        session["logistics_purchase_login"] = {"product": product, "at": int(time.time()),
            "browser": old.get("browser", product == "tsp" and request.args.get("desktop") == "1"), "code": old.get("code", "")}
        return safe_response(redirect(url_for("accounts.signin"), 303))
    if not valid_context(product, user):
        remember(product, user, browser=(product == "tsp" and request.args.get("desktop") == "1"))
    ctx = valid_context(product, user)
    entitled = application_entitled(user, product)
    allowed = purchase_scope(user, product)
    plans = []
    pending_checkout = None
    legal_needed = False
    ready = False
    if allowed and not entitled:
        from legal_enforcement import requirements, legal_acceptance_enabled, LegalAcceptanceError
        if legal_acceptance_enabled():
            try:
                personal, company_docs = requirements(user)
                legal_needed = bool(personal or company_docs)
            except LegalAcceptanceError:
                legal_needed = True
        account = BillingAccount.query.filter_by(customer_id=user.id, company_id=None).first() if product in PERSONAL_PRODUCTS else BillingAccount.query.filter_by(company_id=user.company_id, customer_id=None).first()
        if account:
            pending_checkout = (BillingCheckout.query.join(BillingPrice, BillingPrice.id == BillingCheckout.billing_price_id)
                .filter(BillingCheckout.billing_account_id == account.id, BillingPrice.product == product,
                        BillingCheckout.status.in_(("pending", "open", "awaiting_payment")))
                .order_by(BillingCheckout.created.desc()).first())
        if product in PERSONAL_PRODUCTS:
            ready = bool(current_app.config.get("GUARDIAN_PAYMENT_PROCESSING_READY"))
            if ready and not existing_usable_or_restricted_grant(user, product):
                plans = [p for p in customer_available_plans(user, account) if p.product == product]
        else:
            company = db.session.get(Company, user.company_id)
            ready = bool(company and company_payment_processing_ready())
            if ready and not existing_usable_or_restricted_grant(user, product):
                plans = [row["price"] for row in company_available_plans(user, company, account) if row["price"].product == product]
    if legal_needed:
        session["logistics_legal_return"] = product
    resume_url, _ = continuation(product, user)
    return safe_response(make_response(render_template("logistics_subscribe.html", product=product,
        name=PRODUCTS[product][0], entitled=entitled, allowed=allowed, plans=plans,
        ready=ready, legal_needed=legal_needed, pending_checkout=pending_checkout,
        message=None if entitled else entitlement_message(user, product),
        resume_url=resume_url, cancel_url=app_url(product, "cancelled") if ctx["browser"] else (url_for("accounts.dashboard") if product == "tsp" else PRODUCTS[product][1]),
        billing_endpoint="accounts.billing_store" if product in PERSONAL_PRODUCTS else "accounts.company_billing_store",
        checkout_endpoint="accounts.billing_start_checkout" if product in PERSONAL_PRODUCTS else "accounts.company_billing_start_checkout",
        success_endpoint="accounts.billing_success" if product in PERSONAL_PRODUCTS else "accounts.company_billing_success")))

def success_response(user, checkout, price):
    if not price or price.product not in PRODUCTS:
        return None
    ctx = valid_context(price.product, user)
    if not ctx or (ctx.get("checkout_id") != checkout.id and request.args.get("app_signup") != price.product):
        return None
    product = price.product
    # This function runs only after the original return handler verified checkout ownership.
    # Neither Stripe's redirect nor client-supplied parameters can activate a license.
    entitled = application_entitled(user, product)
    complete = checkout.status == "completed" and bool(checkout.license_id)
    resume_url, browser = continuation(product, user)
    if complete and entitled and browser:
        return safe_response(redirect(resume_url, 303))
    terminal = checkout.status in ("expired", "failed", "cancelled", "canceled")
    return safe_response(make_response(render_template("logistics_checkout_status.html", product=product,
        name=PRODUCTS[product][0], complete=complete, entitled=entitled,
        terminal=terminal, checkout=checkout, resume_url=resume_url,
        status_url=url_for(request.endpoint, session_id=checkout.stripe_session_id, app_signup=product),
        message=entitlement_message(user, product) if complete and not entitled else None)))

def continue_purchase_login(user):
    ctx = session.pop("logistics_purchase_login", None)
    if isinstance(ctx, dict) and ctx.get("product") in PRODUCTS and time.time()-ctx.get("at",0) <= TTL:
        return begin_signup(ctx["product"], user, browser=ctx.get("browser", False), code=ctx.get("code"))
    return None
