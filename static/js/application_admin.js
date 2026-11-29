"use strict";

document.addEventListener("DOMContentLoaded", () => {

    const dialog = document.getElementById(
        "gam-action-dialog"
    );

    const form = document.getElementById(
        "gam-action-form"
    );

    const title = document.getElementById(
        "gam-dialog-title"
    );

    const description = document.getElementById(
        "gam-dialog-description"
    );

    const action = document.getElementById(
        "gam-dialog-action"
    );

    const reason = document.getElementById(
        "gam-dialog-reason"
    );

    const confirm = document.getElementById(
        "gam-dialog-confirm"
    );

    if (
        !dialog ||
        !form ||
        !title ||
        !description ||
        !action ||
        !reason ||
        !confirm
    ) {
        return;
    }

    let submitting = false;


    // =====================================================
    // OPEN ADMINISTRATIVE ACTION DIALOG
    // =====================================================

    document.querySelectorAll(
        "[data-gam-action]"
    ).forEach(button => {

        button.addEventListener("click", () => {

            if (submitting) {
                return;
            }

            const target = button.dataset.url;

            if (!target) {
                return;
            }

            const url = new URL(
                target,
                window.location.origin
            );

            if (
                url.origin !== window.location.origin ||
                !url.pathname.startsWith("/admin/applications/")
            ) {
                return;
            }

            form.action = url.href;

            title.textContent =
                button.dataset.title ||
                "Administrative action";

            description.textContent =
                button.dataset.description || "";

            action.value =
                button.dataset.action || "";

            reason.value = "";

            confirm.textContent =
                button.dataset.confirm || "Confirm";

            confirm.classList.toggle(
                "gam-danger",
                button.dataset.danger === "true"
            );

            confirm.disabled = false;

            dialog.showModal();

            reason.focus();

        });

    });


    // =====================================================
    // CLOSE DIALOG
    // =====================================================

    dialog.querySelectorAll(
        "[data-gam-close]"
    ).forEach(button => {

        button.addEventListener("click", () => {

            if (!submitting) {
                dialog.close();
            }

        });

    });

    dialog.addEventListener("cancel", event => {

        if (submitting) {
            event.preventDefault();
        }

    });


    // =====================================================
    // SUBMIT ADMINISTRATIVE ACTION
    // =====================================================

    form.addEventListener("submit", event => {

        if (submitting) {

            event.preventDefault();

            return;

        }

        const value = reason.value.trim();

        if (!value || value.length > 2000) {

            event.preventDefault();

            reason.setCustomValidity(
                "Please enter a valid administrative reason."
            );

            reason.reportValidity();

            return;

        }

        reason.value = value;

        submitting = true;

        confirm.disabled = true;

        confirm.textContent = "Processing...";

    });

    reason.addEventListener("input", () => {

        reason.setCustomValidity("");

    });

    window.addEventListener("pageshow", () => {

        submitting = false;

        confirm.disabled = false;

    });

});