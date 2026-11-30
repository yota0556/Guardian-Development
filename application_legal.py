
"""
Guardian Development
Application Legal Acceptance
"""

from flask import request

from legal import (
    legal_acceptance_enabled,
    lock_legal_documents,
    record_customer_acceptance,
    record_company_acceptance,
    LegalAcceptanceError,
)

from legal_enforcement import requirements


def application_legal_context(user):

    context = {
        "enabled": False,
        "personal": [],
        "company": [],
        "representative": False,
        "required": False,
        "blocked": False,
        "error": None,
    }

    if not legal_acceptance_enabled():
        return context

    context["enabled"] = True

    try:

        personal, company = requirements(user)

    except LegalAcceptanceError as exc:

        context["blocked"] = True
        context["error"] = str(exc)

        return context

    representative = (
        bool(user.company_id)
        and user.role in ("owner", "admin")
    )

    context.update({

        "personal": personal,

        "company": company,

        "representative": representative,

        "required": bool(personal or company),

        "blocked": bool(
            company and not representative
        ),

    })

    if context["blocked"]:

        context["error"] = (
            "Your company owner or administrator "
            "must accept the outstanding company "
            "agreements before you can authorize "
            "this application."
        )

    return context


def document_identifiers(documents):

    return sorted(

        f"{document.id}:{document.content_hash}"

        for document in documents

    )


def accept_application_legal(user):

    if not legal_acceptance_enabled():
        return

    lock_legal_documents()

    context = application_legal_context(user)

    if context["blocked"]:

        raise LegalAcceptanceError(
            context["error"]
        )

    personal = context["personal"]

    company = context["company"]

    expected_personal = document_identifiers(
        personal
    )

    expected_company = document_identifiers(
        company
    )

    submitted_personal = sorted(
        request.form.getlist(
            "legal_personal_document"
        )
    )

    submitted_company = sorted(
        request.form.getlist(
            "legal_company_document"
        )
    )

    if (
        expected_personal != submitted_personal
        or expected_company != submitted_company
    ):

        raise LegalAcceptanceError(
            "Our legal policies or acceptance status "
            "have changed. Please review the current "
            "policies before continuing."
        )

    if not context["required"]:
        return

    if request.form.get("legal_agree") != "1":

        raise LegalAcceptanceError(
            "You must agree to the applicable "
            "legal policies before authorizing "
            "this application."
        )

    if personal:

        record_customer_acceptance(
            user,
            personal,
            "policy_update",
        )

    if company:

        record_company_acceptance(
            user,
            company,
        )


def application_legal_status(user):

    if not legal_acceptance_enabled():
        return None

    personal, company = requirements(user)

    if personal or company:

        return {

            "error": "legal_acceptance_required",

            "message": (
                "Guardian Development requires "
                "acceptance of its current legal "
                "policies. Please authorize your "
                "application again."
            ),

        }

    return None
