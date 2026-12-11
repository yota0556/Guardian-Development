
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


# BEGIN LOGISTICS DENIAL MESSAGES v2
def logistics_entitlement_message(user, product_slug):
    """Explain an existing denial; never use this function to grant access."""
    from licensing import License, Assignment
    from accounts import Customer, account_available
    from financial_access import financial_access_allowed
    if not account_available(user):
        return 'Your Guardian account is unavailable. Check your account status.'
    name = 'EnRoute' if product_slug == 'enroute' else 'EnTrak'
    grants = License.query.filter_by(product=product_slug)
    individual = grants.filter_by(customer_id=user.id, company_id=None).all()
    company_id = user.company_id
    company = grants.filter_by(company_id=company_id, customer_id=None).all() if company_id else []
    if product_slug == 'entrak' and (not company_id or user.role not in ('owner', 'admin', 'member')):
        if individual:
            return 'Account type mismatch: your EnTrak license belongs to a personal account. EnTrak requires a company-owned license and an assigned seat. Sign in with an eligible company account.'
        return 'Account type mismatch: EnTrak requires a Guardian company account, a company-owned EnTrak license and an assigned seat. Sign in with your company account.'
    correct = individual if product_slug == 'enroute' else company
    wrong = company if product_slug == 'enroute' else individual
    if not correct:
        if wrong:
            if product_slug == 'enroute':
                return 'License account type mismatch: your company owns an EnRoute license, but EnRoute requires an individually owned EnRoute license. Contact Guardian support or obtain a personal license.'
            return 'License account type mismatch: your EnTrak license belongs to a personal account, not your company. EnTrak requires a company-owned license and an assigned seat. Ask your company administrator to arrange access.'
        if product_slug == 'enroute':
            return 'No EnRoute license found. Obtain an individual EnRoute license through Guardian.'
        return 'No EnTrak license found for your company. Ask your company administrator to obtain a company EnTrak license.'
    active = [grant for grant in correct if grant.active]
    usable = [grant for grant in active if financial_access_allowed(grant)]
    if product_slug == 'entrak' and usable:
        assigned = [grant for grant in usable if db.session.get(Assignment, (grant.id, user.id))]
        if not assigned:
            return 'Your company has an active EnTrak license, but you have not been assigned a seat. Ask your company administrator to assign you a seat.'
        owner_missing = False
        over_capacity = False
        for grant in assigned:
            seats = Assignment.query.filter_by(license_id=grant.id)
            if seats.count() > grant.seat_count:
                over_capacity = True
                continue
            owner = seats.join(Customer, Customer.id == Assignment.customer_id).filter(
                Customer.company_id == company_id, Customer.role == 'owner').first()
            if owner is None:
                owner_missing = True
        if owner_missing:
            return 'Your company has an EnTrak license, but its owner is not assigned the included seat. Ask your company administrator to correct the seat assignments.'
        if over_capacity:
            return 'Your company has more assigned EnTrak seats than its license permits. Ask your company administrator to review the seat count.'
    if active and not usable:
        return f'Your {name} license requires billing attention. Contact the license holder or Guardian support.'
    if not active:
        if any(grant.suspended and not grant.revoked for grant in correct):
            return f'Your {name} license is suspended. Contact the license holder or Guardian support.'
        if any(not grant.revoked and not grant.active for grant in correct):
            return f'Your {name} license has expired. Renew it or contact the license holder.'
        if all(grant.revoked for grant in correct):
            return f'Your {name} license has been revoked. Contact the license holder or Guardian support.'
    return f'Your {name} license could not be verified. Review your Guardian account and license assignments.'
# END LOGISTICS DENIAL MESSAGES v2

def entitlement_message(user, product_slug):
    if product_slug in ('enroute', 'entrak'):
        return logistics_entitlement_message(user, product_slug)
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
