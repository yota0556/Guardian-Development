# Guardian Development — concurrent device authorization fix

Copy the included files into the existing Guardian Development website repository, preserving paths. Do not deploy them to EnRoute. Back up Guardian's PostgreSQL database. Deploy the website changes, then run in the Guardian Railway web service console:

    flask --app main migrate-application-sessions

The command creates a per-customer/product/device partial unique index and drops the previous per-customer/product unique index, in one transaction. Existing sessions are preserved. Run as the existing database owner. The command is repeatable. No EnRoute database changes are needed.

Verify EnRoute's product setting Maximum active application sessions per user is at least 2. Initiate a fresh authorization on the second browser. Existing sessions on different devices remain independent. Reauthorizing a device replaces its own session only; expired sessions do not consume capacity. Lowering the product limit does not automatically revoke existing sessions; new logins enforce the updated limit. Existing legal and licensing checks remain in place.

Tests: three policy/index unit tests passed against in-memory SQLite; Python syntax checks passed. Full Guardian Flask integration and live PostgreSQL were not tested in this environment. Do not roll back to the old index without resolving multiple unrevoked sessions first.
