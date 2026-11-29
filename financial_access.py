
from sqlalchemy import or_

from billing import (
    BillingFinancialRestriction,
    now
)


BLOCKING_FINANCIAL_STATUSES = (

    'active',

    'permanent'

)


def financial_access_allowed(license):

    if license.source != 'stripe':

        return True

    current_time = now()

    restriction = (
        BillingFinancialRestriction.query.filter(

            BillingFinancialRestriction.license_id
                == license.id,

            BillingFinancialRestriction.status.in_(
                BLOCKING_FINANCIAL_STATUSES
            ),

            or_(

                BillingFinancialRestriction.coverage_start.is_(
                    None
                ),

                BillingFinancialRestriction.coverage_start
                    <= current_time

            ),

            or_(

                BillingFinancialRestriction.coverage_end.is_(
                    None
                ),

                BillingFinancialRestriction.coverage_end
                    > current_time

            )

        ).first()
    )

    return restriction is None


def exclude_financially_restricted_licenses(
    query,
    license_model
):

    current_time = now()

    restriction_exists = (
        BillingFinancialRestriction.query.filter(

            BillingFinancialRestriction.license_id
                == license_model.id,

            BillingFinancialRestriction.status.in_(
                BLOCKING_FINANCIAL_STATUSES
            ),

            or_(

                BillingFinancialRestriction.coverage_start.is_(
                    None
                ),

                BillingFinancialRestriction.coverage_start
                    <= current_time

            ),

            or_(

                BillingFinancialRestriction.coverage_end.is_(
                    None
                ),

                BillingFinancialRestriction.coverage_end
                    > current_time

            )

        ).exists()
    )

    return query.filter(

        or_(

            license_model.source != 'stripe',

            ~restriction_exists

        )

    )
