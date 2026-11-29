
from dotenv import load_dotenv

load_dotenv()

from billing import stripe_client


def main():

    client = stripe_client()

    configuration = client.v1.billing_portal.configurations.create(
        {
            'business_profile': {

                'headline': (
                    'Guardian Development - Company Billing'
                )

            },

            'default_return_url': (
                'https://www.guardiandevelopment.net/company/billing'
            ),

            'metadata': {

                'guardian_account_type': 'company'

            },

            'features': {

                'customer_update': {

                    'enabled': True,

                    'allowed_updates': [

                        'email',

                        'address',

                        'phone',

                        'tax_id'

                    ]

                },

                'invoice_history': {

                    'enabled': True

                },

                'payment_method_update': {

                    'enabled': True

                },

                'subscription_cancel': {

                    'enabled': True,

                    'mode': 'immediately',

                    'proration_behavior': 'none',

                    'cancellation_reason': {

                        'enabled': True,

                        'options': [

                            'too_expensive',

                            'missing_features',

                            'switched_service',

                            'unused',

                            'customer_service',

                            'too_complex',

                            'other'

                        ]

                    }

                },

                'subscription_update': {

                    'enabled': False

                }

            }

        },

        options={

            'idempotency_key': 'guardian-company-portal-v1'

        }

    )


    print()

    print('Company billing portal created successfully.')

    print()

    print(f'Configuration ID: {configuration.id}')

    print()

    print('Add the following environment variable to Railway:')

    print()

    print(
        f'STRIPE_COMPANY_PORTAL_CONFIGURATION_ID='
        f'{configuration.id}'
    )

    print()


if __name__ == '__main__':

    main()
