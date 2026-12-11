Guardian registration validation fix

Based on Guardian Development(4).zip. Copy accounts.py and templates/customer_register.html into the corresponding locations in your Guardian website repository. Review the diff before committing, especially if these files have changed since that upload. Keep your existing EnRoute SSO and company integration files.

The registration route now identifies invalid username, email, full name, password and company name separately. Password length remains 12–256 characters. Username requirements are shown on the registration form. No database migrations or environment changes are required.

Validation: 12 isolated cases executing the actual registration function with framework stubs, stopping before database writes; syntax compilation passed. The full Flask application, CAPTCHA, legal acceptance, email delivery and live deployment were not tested. No real credentials were used.
