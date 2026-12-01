
"""
Guardian Development
Application Entitlement Management
"""

from management import db, Product
from licensing import licensed


def application_requires_license(product_slug):

    product = db.session.get(Product, product_slug)

    if product is None:
        return True

    data = product.data or {}

    access = data.get("access", "licensed")

    return access not in ("free", "account")


def application_entitled(user, product_slug):

    product = db.session.get(Product, product_slug)

    if product is None or user is None:
        return False

    if not application_requires_license(product_slug):
        return True

    return licensed(user, product_slug)


def entitlement_message(user, product_slug):
    from licensing import License, Assignment
    from accounts import account_available
    from financial_access import financial_access_allowed
    from sqlalchemy import or_
    if not account_available(user): return 'Your account is unavailable.'
    q = License.query.filter(or_(License.product==product_slug, License.product.is_(None)))
    q = q.filter_by(company_id=user.company_id) if user.company_id else q.filter_by(customer_id=user.id)
    grants = q.all()
    assigned = [l for l in grants if not user.company_id or db.session.get(Assignment,(l.id,user.id))]
    if any(l.active and not financial_access_allowed(l) for l in assigned): return 'Your account requires billing attention.'
    if user.company_id and any(l.active and financial_access_allowed(l) for l in grants if l not in assigned): return 'Your company owns a license, but you have not been assigned a seat.'
    if any(l.suspended and not l.revoked for l in assigned): return 'Your software license has been suspended.'
    if any(not l.revoked and not l.active for l in assigned): return 'Your software license has expired.'
    if any(l.revoked for l in assigned): return 'Your software license has been revoked.'
    return 'Your account does not have an active license for this application.'
