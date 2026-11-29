"""
Guardian Development
Application Security Integration
"""

from management import db

from application_licensing import (
    ApplicationSession,
    ApplicationAuthorization,
    now
)


# =========================================================
# REVOKE APPLICATION ACCESS
# =========================================================

def revoke_application_access(
    customer_ids,
    reason='Account security updated'
):

    if isinstance(customer_ids, str):

        customer_ids = [customer_ids]

    customer_ids = sorted(set(
        customer_id
        for customer_id in customer_ids
        if customer_id
    ))

    result = {
        'application_sessions': 0,
        'application_authorizations': 0
    }

    if not customer_ids:

        return result

    reason = (
        reason or 'Account security updated'
    )[:250]


    # -----------------------------------------------------
    # Revoke approved application authorizations
    # -----------------------------------------------------

    authorizations = (
        ApplicationAuthorization.query
        .filter(
            ApplicationAuthorization.customer_id.in_(
                customer_ids
            ),

            ApplicationAuthorization.status.in_(
                ('pending', 'approved')
            )
        )
        .order_by(ApplicationAuthorization.id)
        .populate_existing()
        .with_for_update()
        .all()
    )

    for authorization in authorizations:

        authorization.status = 'denied'

        result['application_authorizations'] += 1


    # -----------------------------------------------------
    # Revoke existing application sessions
    # -----------------------------------------------------

    sessions = (
        ApplicationSession.query
        .filter(
            ApplicationSession.customer_id.in_(
                customer_ids
            ),

            ApplicationSession.revoked.is_(False)
        )
        .order_by(ApplicationSession.id)
        .populate_existing()
        .with_for_update()
        .all()
    )

    for application in sessions:

        application.revoke(reason)

        result['application_sessions'] += 1

    return result