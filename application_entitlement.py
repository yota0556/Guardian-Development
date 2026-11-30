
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
