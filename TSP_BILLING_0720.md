# TSP 0.7.20 — Manage Subscription

Deploy the Guardian 0.7.20 billing-handoff patch before rebuilding TSP with Build_EXE.bat. The updated SDK 0.2.5 is bundled. No environment-variable or database-schema changes are required. Keep existing SECRET_KEY and application credentials. No EnRoute or EnTrak update is required.

## Behavior
Account > Manage Subscription opens the existing Guardian billing page, initially filtered to TSP, inside a new off-the-record Qt WebEngine view. The application obtains a 60-second, single-use ticket from Guardian using the existing TSP bearer. The bearer never enters the web view, and the ticket is submitted in an HTTPS POST body, never a URL. Guardian stores a hash in its existing customer_token table, consumes it transactionally, and issues a billing-only browser session for up to 30 minutes (never beyond the application session). Account security, licensing/device authorization and general company administration cannot be accessed through the restricted session. Company employees without billing permissions are denied. Existing personal and company billing permissions, CSRF checks, Stripe configuration and ownership validation remain in force. The browser profile is discarded on dialog close. Reconnect requests a new one-time ticket. No passwords or card data are collected by TSP itself.

## Test results and staging checks
143 TSP tests passed, 10 skipped (optional dependencies/fixtures). 34 selected Guardian tests passed (including nine new handoff tests exercising real signed tickets and SQLite with a mocked Flask boundary); license diagnostic script passed; 10 standalone SDK tests passed. Full Flask/Stripe runtime, PostgreSQL row-lock behavior, Qt WebEngine and Windows EXE build were not tested here. An unrestricted unittest discovery attempt also encountered missing keyring and an older diagnostic script that expects a path argument; explicitly selected suites passed. Full deploy verification:
- Deploy Guardian first, rebuild TSP and confirm About reports 0.7.20. Test both a fresh sign-in and a restored session after reopening TSP.
- Open Account > Manage Subscription and confirm correct account, TSP filter, no second Guardian login, and no external browser.
- Exercise Stripe test-mode portal, cancellation/return, and invoice/payment links. Stripe/bank authentication may still require verification. A manual/developer license may not have a Stripe subscription.
- Check company billing manager and employee behavior; no access to full account settings through the restricted session.
- Reopen after closing; test expiry/reconnect, revoked application session, disabled account/device, and invalid/replayed ticket. Confirm existing normal website sign-in and EnRoute/EnTrak onboarding remain intact.
- Verify existing project editing and license monitoring after returning to TSP. The billing window does not grant or renew a license itself.
