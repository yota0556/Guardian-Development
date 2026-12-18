# TSP 0.7.19 — in-app Guardian account and subscription onboarding

## Deploy
1. Apply the Guardian website update first, based on `Guardian_Development_One_Click_Signup.zip` (the prior EnRoute/EnTrak onboarding release). If the live Guardian repository has newer changes, review and merge the changed files instead of replacing the repository wholesale.
2. In Guardian, ensure the existing product slug is exactly `tsp`; for personal self-service subscription onboarding, configure an active, visible, non-seat-based subscription price for the personal (or both) audience with a valid Stripe price, and enable payment processing. TSP reads the actual catalog; no price is hardcoded. Existing Guardian license types, assignments, wildcard access and entitlement rules are unchanged. Company owners can use the existing company billing page if company plans are configured; the direct TSP plan selector is personal-only.
3. Rebuild TSP with the included `Build_EXE.bat`. The existing PySide6 install includes the Qt WebEngine modules; the explicit Addons dependency and PyInstaller imports ensure they are included. WebEngine increases package size; test a clean Windows machine. The Windows version metadata is 0.7.19. `Launch.bat` remains available for source testing.
4. The SDK 0.2.4 is already bundled in TSP. Other apps can continue using their SDK as-is. For a future desktop client, `GuardianClient.authenticate(on_browser=..., cancel_event=..., open_browser=False)` delegates presentation to the app without calling `webbrowser.open`; the default behavior is unchanged. The callback receives a Guardian verification URL and public user code; use a UI-thread signal.

## How the flow works
- A valid saved TSP session restores without showing the embedded account page. Otherwise, TSP starts the existing Guardian device authorization on a worker thread and displays the first-party authorization URL in an in-app Qt WebEngine window. The `browser=1` flag enables Guardian's existing login continuation.
- Registration, sign-in, two-factor challenges, legal acceptance, and Stripe-hosted checkout are loaded in that window. For email verification or recovery, copy the link from the email and use **Paste email link...**; the allowed path is `/account/token/<token>` on Guardian's HTTPS origin. Access to email itself remains outside TSP.
- On a personal account with no eligible license, Guardian redirects to `/account/subscribe/tsp`. Only eligible TSP plans are listed. Existing billing, duplicate-checkout and CSRF protection are reused. The standard Stripe hosted payment flow and verified webhook still issue the license.
- A verified completed checkout with a current entitlement returns to a fixed Guardian desktop-event URL. TSP treats it only as a signal to cancel any previous poll and start a fresh Guardian authorization. It never grants access based on a browser URL or payment return alone. If the original code expires while checkout is open, checkout stays open and can finish; the retry button is available. Approving authorization and passing all Guardian session/entitlement checks are still required.
- Account > Subscription & billing opens Guardian inside TSP. The ephemeral web profile may require sign-in again; it does not replace or expose the SDK's session token. The existing company billing page remains available to company owners.
- The view uses an off-the-record Qt WebEngine profile, HTTPS navigation, no external browser launches, denied feature permissions and no native card/password collection. External payment authentication pages not on known Stripe/Link domains require an explicit confirmation inside TSP. Some payment methods may require features that the embedded browser does not support; no external browser fallback launches automatically. Use a compatible payment method or report the failure. Keep Qt WebEngine updated for security fixes.

## Guardian changed files (relative to the prior onboarding release)
- `application_auth.py`
- `logistics_signup.py`
- `billing_checkout.py`
- `templates/logistics_subscribe.html`
- `templates/customer_login.html`
- `test_logistics_signup_core.py`
- This deployment note.

No database migration, new environment variable, Stripe key or licensing policy change is required. No EnRoute or EnTrak update is required. The original payment webhook and entitlement enforcement are unchanged.

## Testing performed
- TSP: `python -m pytest -q` — 137 passed, 10 skipped (Qt/optional fixtures). Includes new URL policy, SDK no-browser, and simulated LoginDialog state tests. No Windows executable was built here.
- Guardian: `python test_logistics_signup_core.py` — 14 passed (dependency-light Flask/DB mocks); existing application session policy (3), logistics entitlement (3), owner seat provisioning (5), and license messages checks also passed. The full Flask application/device auth integration test could not run because Flask/Stripe/keyring and other runtime dependencies were not available.
- SDK: `python -m unittest test_subscription_url test_embedded_auth -v` — 8 passed. Python syntax compilation and ZIP integrity checks.

## Required staging / Windows smoke test before accepting live payments
- Launch a clean build without a cached license. Confirm the embedded dialog renders, browser process is packaged, no standalone browser opens, and TSP's OpenGL viewport still works after login.
- Existing licensed account: authorize, close the account window automatically, restore on next launch. Test legal acceptance, two-factor challenge, denied authorization, retry and signing out; no saved paint/project should be lost. Check sign-in and lock dialog on license cancellation.
- New account: register, complete CAPTCHA and email verification (copy email link into TSP), sign in, see only real eligible TSP prices. Test personal and company accounts; existing company grants should still authorize normally.
- Stripe TEST mode: successful card checkout and 3DS challenge, cancel checkout, decline, resume existing pending checkout, delayed webhook, and payment after original authorization has expired. Verify the correct Guardian license is issued only once by verified payment; access remains blocked until the user authorizes and the SDK successfully validates it. Test Stripe/Link and any other enabled payment method; desktop WebEngine compatibility is not guaranteed until verified.
- Check account switching, blocked/unrecognized domains, no plaintext credentials or card information in TSP logs, and close/retry while a worker is running.
- Check EnRoute/EnTrak sign-in and checkout on staging (same prior flow preserved). Do not accept live payments until these tests pass.
