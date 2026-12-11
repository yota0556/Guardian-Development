
"""
Guardian Development
Application Entitlement Management
"""

from management import db, Product
from licensing import licensed


# BEGIN LOGISTICS PRODUCT ENTITLEMENT v1
def logistics_entitled(user, product_slug):
    from licensing import License, Assignment, now
    from accounts import Customer, account_available
    from financial_access import exclude_financially_restricted_licenses
    from sqlalchemy import or_
    if not account_available(user):
        return False
    # Do not honor wildcard, free or other-product licenses for these two apps.
    grants = License.query.filter_by(product=product_slug, revoked=False, suspended=False).filter(
        or_(License.expires.is_(None), License.expires > now()))
    grants = exclude_financially_restricted_licenses(grants, License)
    if product_slug == 'enroute':
        return grants.filter_by(customer_id=user.id, company_id=None).first() is not None
    if not user.company_id or user.role not in ('owner', 'admin', 'member'):
        return False
    for license in grants.filter_by(company_id=user.company_id, customer_id=None).all():
        # The base subscription includes the owner's first seat. Assign it to
        # the owner in Guardian; additional unique users consume assigned seats.
        if not db.session.get(Assignment, (license.id, user.id)):
            continue
        assigned = Assignment.query.filter_by(license_id=license.id)
        if assigned.count() > license.seat_count:
            continue
        owner = assigned.join(Customer, Customer.id == Assignment.customer_id).filter(
            Customer.company_id == user.company_id, Customer.role == 'owner').first()
        if owner is not None:
            return True
    return False
# END LOGISTICS PRODUCT ENTITLEMENT v1

def application_requires_license(product_slug):

    if product_slug in ('enroute', 'entrak'):
        return True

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

    if product_slug in ('enroute', 'entrak'):
        return logistics_entitled(user, product_slug)

    if not application_requires_license(product_slug):
        return True

    return licensed(user, product_slug)


def entitlement_message(user, product_slug):
    if product_slug == 'enroute':
        return 'EnRoute requires an active individual EnRoute license.'
    if product_slug == 'entrak':
        return 'EnTrak requires an active company EnTrak license and an assigned seat; the owner must occupy the included first seat.'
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
