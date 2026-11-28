# Guardian Development V2

Public website plus administrator console and signed software release API.

## Local setup
Use Python 3.12. Install `pip install -r requirements.txt`. Copy `.env.example` to `.env` and retain your existing R2 and contact settings. Generate SECRET_KEY with `python -c "import secrets; print(secrets.token_hex(32))"`. SQLite and in-memory rate limiting are local defaults only.

Run:

```
flask --app main init-db
flask --app main seed-products
flask --app main create-admin yourusername
python main.py
```

Enter the displayed TOTP secret manually in an authenticator (time based, six digits, 30 seconds). Store it securely; no web recovery flow is provided. Open http://localhost:8080/admin/. Test R2 from the dashboard.

## Railway
Add PostgreSQL and Redis services and reference their DATABASE_URL and REDIS_URL in the web service. Set APP_ENV=production, SECRET_KEY, R2 variables and RELEASE_PUBLIC_KEY. Use the same database initialization and seed commands in a Railway shell with service environment variables. Create the admin once. For subsequent schema changes use Flask-Migrate; this starter uses create_all and does not ship a migration history. Before making schema changes establish a baseline with `flask --app main db init`, generate the initial migration against an empty database, review it and stamp the existing database. Back up before changes. Do not expose the development server publicly.

## Signing and releases
On your own computer, outside the repository, generate a private key once:

```
python tools/sign_release.py generate guardian-release.key
```

Set the printed RELEASE_PUBLIC_KEY in the website environment. Keep the private key offline and backed up securely. Sign a ZIP:

```
python tools/sign_release.py sign guardian-release.key tsp 1.0.0 TSP.zip
```

Paste the resulting signature in the new release form, upload the same ZIP and publish the draft. The server verifies the signed product, version, size, SHA256 and platform. Published packages are immutable through the UI. Beta final versions can be promoted to stable. Withdrawal stops new download grants, not already issued five-minute URLs. Download counts are grants, not completed downloads. Uploads pass through the web server (default 512 MiB limit including multipart overhead); hosting limits may be lower. Failed uploads can leave orphan objects; inspect R2 manually. R2 test checks listing only.

## API (controlled testing only)
Set UPDATE_TOKEN_TSP_STABLE, UPDATE_TOKEN_TSP_BETA, UPDATE_TOKEN_TSP_DEVELOPMENT to distinct random secrets for private testing. Do not embed these in shipped EXEs. Production per-user authorization must be integrated with TSP licensing before customer distribution.

GET /api/v1/products/tsp/updates?version=1.0.0&channel=stable with Authorization: Bearer TOKEN. If an update exists, response includes manifest, signature, relative download_url, notes and mandatory flag. GET the download_url with the same authorization; follow the redirect without forwarding credentials to R2. The updater must pin the public key, verify canonical manifest JSON (sorted keys, compact separators, UTF-8), enforce product/platform/version and verify size and SHA256 before installation. Channel, mandatory flag and notes are server metadata, not signed. No automatic downgrade is offered. The client updater, rollback, key rotation, entitlement integration and completed-download tracking are not implemented. Do not deploy unattended updates until those are tested.

## Verification
Python syntax and archive integrity checked; Flask dependencies unavailable in the build environment, so end-to-end runtime, PostgreSQL, Redis and R2 tests are required. Legal pages remain starter drafts.
