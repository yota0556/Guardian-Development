"use strict";

document.addEventListener("DOMContentLoaded", () => {

    const dialog = document.getElementById(
        "gca-action-dialog"
    );

    const form = document.getElementById(
        "gca-action-form"
    );

    const title = document.getElementById(
        "gca-dialog-title"
    );

    const description = document.getElementById(
        "gca-dialog-description"
    );

    const confirm = document.getElementById(
        "gca-dialog-confirm"
    );

    if (
        !dialog ||
        !form ||
        !title ||
        !description ||
        !confirm
    ) {
        return;
    }

    let submitting = false;

    let confirmationLabel = "Confirm";


    // =====================================================
    // OPEN CONFIRMATION DIALOG
    // =====================================================

    document.querySelectorAll(
        "[data-gca-action]"
    ).forEach(button => {

        button.addEventListener("click", () => {

            if (submitting) {
                return;
            }

            if (!button.dataset.url) {
                return;
            }

            const url = new URL(
                button.dataset.url,
                window.location.origin
            );

            if (url.origin !== window.location.origin) {
                return;
            }

            form.action = url.href;

            confirmationLabel =
                button.dataset.title || "Confirm";

            title.textContent =
                confirmationLabel;

            description.textContent =
                button.dataset.description || "";

            confirm.textContent =
                confirmationLabel;

            confirm.disabled = false;

            dialog.showModal();

            const cancelButton = dialog.querySelector(
                ".gam-dialog-buttons [data-gca-close]"
            );

            if (cancelButton) {
                cancelButton.focus();
            }

        });

    });


    // =====================================================
    // CLOSE DIALOG
    // =====================================================

    dialog.querySelectorAll(
        "[data-gca-close]"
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
    // FORM SUBMISSION
    // =====================================================

    form.addEventListener("submit", event => {

        if (submitting) {

            event.preventDefault();

            return;

        }

        submitting = true;

        confirm.disabled = true;

        confirm.textContent = "Processing...";

    });


    // =====================================================
    // BROWSER HISTORY RESTORATION
    // =====================================================

    window.addEventListener("pageshow", () => {

        submitting = false;

        confirm.disabled = false;

        confirm.textContent = confirmationLabel;

        if (dialog.open) {

            dialog.close();

        }

    });

});