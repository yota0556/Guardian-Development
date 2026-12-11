"""Apply to Guardian after the EnRoute/EnTrak strict licensing update.
Usage: python apply_guardian_license_messages.py /path/to/guardian
"""
from pathlib import Path
import ast
import re
import sys

HELPER = '''# BEGIN LOGISTICS DENIAL MESSAGES v2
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

'''

TEMPLATE = '''{% extends 'base.html' %}
{% block title %}EnRoute authorization | Guardian Development{% endblock %}
{% block content %}
<link rel="stylesheet" href="{{ url_for('static', filename='css/application_auth.css') }}">
<section class="wrap section ga-authorization-page">
  <div class="ga-authorization-card">
    <span class="ga-eyebrow">GUARDIAN DEVELOPMENT</span>
    <h1>EnRoute access unavailable</h1>
    <p class="ga-description" role="alert">{{ message }}</p>
    <a class="ga-button" href="{{ return_url }}">Return to EnRoute</a>
    <p class="ga-muted">Review your Guardian account or sign in using the correct account before trying again.</p>
  </div>
</section>
{% endblock %}
'''


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError('Unexpected source version; no files written. Anchor: ' + old[:100])
    return source.replace(old, new, 1)


def entitlement(source):
    if '# BEGIN LOGISTICS DENIAL MESSAGES v2' in source:
        return source
    if '# BEGIN LOGISTICS PRODUCT ENTITLEMENT v1' not in source:
        raise ValueError('Apply the strict logistics entitlement update first.')
    old = "    if product_slug == 'enroute':\n        return 'EnRoute requires an active individual EnRoute license.'\n    if product_slug == 'entrak':\n        return 'EnTrak requires an active company EnTrak license and an assigned seat; the owner must occupy the included first seat.'\n"
    source = replace_once(source, old, "    if product_slug in ('enroute', 'entrak'):\n        return logistics_entitlement_message(user, product_slug)\n")
    return replace_once(source, 'def entitlement_message(user, product_slug):', HELPER + 'def entitlement_message(user, product_slug):')


def authorize(source):
    new = "            error = entitlement_message(user, authorization.product) if authorization.product in ('enroute', 'entrak') else (\n                'Your Guardian account does not have an active license for this application.'\n            )"
    if new in source:
        return source
    old = re.compile(r"            error = \(\s*'Your Guardian account does not have an '\s*'active license for this application\.'\s*\)")
    source, count = old.subn(lambda _: new, source)
    if count != 1:
        raise ValueError('Cannot locate authorization page denial; no files written.')
    return source


def sso(source):
    if 'guardian_logistics_denied.html' in source:
        return source
    source = replace_once(source, 'from flask import request, session, g, redirect, url_for, make_response', 'from flask import request, session, g, redirect, url_for, make_response, render_template')
    source = replace_once(source, 'from application_auth import application_error, application_entitled, application_device_poll', 'from application_auth import application_error, application_entitled, application_device_poll\nfrom application_entitlement import entitlement_message')
    source = replace_once(source, "    if not account_available(user) or not application_entitled(user,'enroute'):return return_to_enroute(claims['mode'],guardian_error='license_required')", "    if not account_available(user) or not application_entitled(user,'enroute'):\n        # Show the reason on Guardian itself; older EnRoute clients need no update.\n        target = return_to_enroute(claims['mode'],guardian_error='license_required').headers['Location']\n        response = make_response(render_template('guardian_logistics_denied.html', message=entitlement_message(user,'enroute'), return_url=target), 403)\n        response.headers['Cache-Control']='no-store'\n        response.headers['Referrer-Policy']='no-referrer'\n        return response")
    return replace_once(source, "db.session.rollback();return application_error('license_required','An active entitlement is required.',403)", "message=entitlement_message(user,'enroute');db.session.rollback();return application_error('license_required',message,403)")


def main(root):
    edits = {}
    for name, transform in [('application_entitlement.py', entitlement), ('application_auth.py', authorize)]:
        path = root/name
        edits[path] = transform(path.read_text(encoding='utf-8'))
    if (root/'enroute_sso.py').exists():
        path = root/'enroute_sso.py'
        edits[path] = sso(path.read_text(encoding='utf-8'))
        path = root/'templates'/'guardian_logistics_denied.html'
        if path.exists() and path.read_text(encoding='utf-8') != TEMPLATE:
            raise ValueError('Unexpected existing denial template; no files written.')
        edits[path] = TEMPLATE
    for path, content in edits.items():
        if path.suffix == '.py':
            ast.parse(content, filename=str(path))
    for path, content in edits.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_text(encoding='utf-8') != content:
            path.write_text(content, encoding='utf-8')
            print('Updated', path)
    print('Review the diff and deploy Guardian. No migrations or application updates required.')

if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]))
