
"""Browser account legal acceptance enforcement."""

from flask import (
    g,
    request,
    redirect,
    url_for,
    render_template,
    abort,
    flash,
    jsonify,
)

from sqlalchemy.exc import IntegrityError

from management import db

from legal import (
    legal_acceptance_enabled,
    registration_legal_documents,
    pending_customer_documents,
    pending_company_documents,
    lock_legal_documents,
    record_customer_acceptance,
    record_company_acceptance,
    LegalAcceptanceError,
)


# Preserve access to subscription cancellation
# and account security.
EXEMPT = {
    "legal_acceptance",
    "logout",
    "signin",
    "recover",
    "token",
    "two_factor_login",
    "billing_store",
    "billing_portal",
    "billing_cancel",
    "billing_success",
    "company_billing_store",
    "company_billing_portal",
    "company_billing_cancel",
    "company_billing_success",
    "settings",
    "settings_password",
    "settings_sessions",
    "settings_sessions_revoke",
    "two_factor",
    "two_factor_start",
    "two_factor_setup",
    "two_factor_disable",
    "two_factor_recovery",
    "application_authorize",
    "logistics_subscribe",
    "enroute_sign_in",
}


def requirements(user):

    if not registration_legal_documents():
        raise LegalAcceptanceError(
            "The legal documents are not yet available."
        )

    personal = pending_customer_documents(user.id)

    company = (
        pending_company_documents(user.company_id)
        if user.company_id
        else []
    )

    if not all(
        document.verify_content()
        for document in personal + company
    ):
        raise LegalAcceptanceError(
            "Legal document verification failed."
        )

    return personal, company


def register_legal_enforcement(accounts):

    @accounts.before_request
    def enforce_legal_acceptance():

        if not legal_acceptance_enabled() or not g.customer:
            return

        endpoint = (
            request.endpoint or ""
        ).split(".")[-1]

        if endpoint in EXEMPT:
            return

        try:
            personal, company = requirements(g.customer)

        except LegalAcceptanceError:
            abort(503)

        if personal or company:

            if request.method not in ("GET", "HEAD"):
                return jsonify(
                    error="legal_acceptance_required",
                    acceptance_url=url_for(
                        "accounts.legal_acceptance"
                    ),
                ), 403

            return redirect(
                url_for("accounts.legal_acceptance")
            )


    @accounts.route(
        "/legal-acceptance",
        methods=["GET", "POST"],
    )
    def legal_acceptance():

        if not g.customer:
            return redirect(
                url_for("accounts.signin")
            )

        if not legal_acceptance_enabled():
            return redirect(
                url_for("accounts.dashboard")
            )

        from accounts import Customer, account_available

        user = g.customer

        try:

            if request.method == "POST":

                lock_legal_documents()

                user = (
                    Customer.query
                    .filter_by(id=user.id)
                    .populate_existing()
                    .with_for_update()
                    .first()
                )

                if not account_available(user):
                    abort(403)

            personal, company = requirements(user)

            representative = (
                user.role in ("owner", "admin")
                and bool(user.company_id)
            )

            actionable = (
                company if representative else []
            )

            if not personal and not company:
                from logistics_signup import legal_return
                continuation = legal_return(user)
                if continuation is not None:
                    return continuation
                return redirect(
                    url_for("accounts.dashboard")
                )

            if request.method == "POST":

                for scope, documents in [
                    ("personal", personal),
                    ("company", actionable),
                ]:

                    expected = sorted(
                        f"{document.id}:{document.content_hash}"
                        for document in documents
                    )

                    submitted = sorted(
                        request.form.getlist(
                            scope + "_document"
                        )
                    )

                    if submitted != expected:
                        raise LegalAcceptanceError(
                            "Documents changed. Review the "
                            "current versions and try again."
                        )

                    if (
                        documents
                        and request.form.get(
                            scope + "_accept"
                        ) != "1"
                    ):
                        raise LegalAcceptanceError(
                            "Please confirm each applicable "
                            "agreement."
                        )

                record_customer_acceptance(
                    user,
                    personal,
                    "policy_update",
                )

                if actionable:
                    record_company_acceptance(
                        user,
                        actionable,
                    )

                db.session.commit()

                return redirect(
                    url_for("accounts.legal_acceptance")
                )

        except (
            LegalAcceptanceError,
            IntegrityError,
        ) as exc:

            db.session.rollback()

            if request.method == "POST":

                flash(
                    str(exc)
                    if isinstance(exc, LegalAcceptanceError)
                    else (
                        "Acceptance changed concurrently. "
                        "Please review again."
                    )
                )

                return redirect(
                    url_for("accounts.legal_acceptance")
                )

            return render_template(
                "customer_legal_acceptance.html",
                unavailable=True,
            ), 503

        return render_template(
            "customer_legal_acceptance.html",
            personal=personal,
            company=company,
            representative=representative,
        )
