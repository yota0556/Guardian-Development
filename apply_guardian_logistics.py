"""Add strict EnRoute/EnTrak entitlement rules to the existing Guardian source.
Usage: python apply_guardian_logistics.py /path/to/guardian-repository
Review git diff, deploy Guardian first. No schema migration. Idempotent.
"""
from pathlib import Path
import sys, ast

HELPER = r'''# BEGIN LOGISTICS PRODUCT ENTITLEMENT v1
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

'''

def transform_entitlement(source):
    if '# BEGIN LOGISTICS PRODUCT ENTITLEMENT v1' in source:return source
    anchor='def application_requires_license(product_slug):'
    if source.count(anchor)!=1:raise ValueError('Cannot find application_requires_license; review current Guardian source.')
    source=source.replace(anchor,HELPER+anchor,1)
    anchor='def application_requires_license(product_slug):\n'
    source=source.replace(anchor,anchor+"\n    if product_slug in ('enroute', 'entrak'):\n        return True\n",1)
    anchor='    if not application_requires_license(product_slug):'
    if source.count(anchor)!=1:raise ValueError('Cannot locate entitlement guard; no changes written.')
    source=source.replace(anchor,"    if product_slug in ('enroute', 'entrak'):\n        return logistics_entitled(user, product_slug)\n\n"+anchor,1)
    anchor='def entitlement_message(user, product_slug):\n'
    if source.count(anchor)!=1:raise ValueError('Cannot locate entitlement message; no changes written.')
    source=source.replace(anchor,anchor+"    if product_slug == 'enroute':\n        return 'EnRoute requires an active individual EnRoute license.'\n    if product_slug == 'entrak':\n        return 'EnTrak requires an active company EnTrak license and an assigned seat; the owner must occupy the included first seat.'\n",1)
    return source

def transform_access(source):
    if "'product_scope':" in source:return source
    if 'company_name' not in source or 'company_role' not in source:
        raise ValueError('Install the earlier Guardian company metadata integration first.')
    anchor="            'authorized': True,"
    if source.count(anchor)!=1:raise ValueError('Cannot locate verified license response; no changes written.')
    return source.replace(anchor,anchor+"\n\n            'product_scope': {'enroute': 'personal', 'entrak': 'company'}.get(application_session.product),\n            'seat_assigned': application_session.product == 'entrak',",1)

def main():
    if len(sys.argv)!=2:raise SystemExit(__doc__)
    root=Path(sys.argv[1]); edits={}
    for name,fn in [('application_entitlement.py',transform_entitlement),('application_access.py',transform_access)]:
        path=root/name;old=path.read_text(encoding='utf-8');new=fn(old);ast.parse(new);edits[path]=new
    for path,new in edits.items():
        path.write_text(new,encoding='utf-8');print('Updated',path)
    print('Review git diff; configure exact licensed products and seat assignments before deployment.')
if __name__=='__main__':main()
