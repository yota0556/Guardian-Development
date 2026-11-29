
"use strict";

document.addEventListener("DOMContentLoaded", () => {

    const dialog = document.getElementById("gc-seat-dialog");

    if (!dialog) return;

    const get = id => document.getElementById(`gc-seat-${id}`);

    const executionEnabled =
        dialog.dataset.executionEnabled === "true";

    const quantityInput = get("quantity");
    const previewButton = get("preview-button");
    const confirmButton = get("confirm");

    let selected = null;
    let preview = null;
    let busy = false;
    let pending = false;
    let expirationTimer = null;
    let generation = 0;


    // =====================================================
    // API REQUESTS
    // =====================================================

    async function requestJSON(url, options = {}) {

        const response = await fetch(url, {
            credentials: "same-origin",
            cache: "no-store",
            ...options,
            headers: {
                "Accept": "application/json",
                ...(options.headers || {})
            }
        });

        let data;

        try {
            data = await response.json();
        } catch {
            throw new Error(
                "Unable to retrieve the billing information."
            );
        }

        if (!response.ok || !data.success) {
            throw new Error(
                data.error || "The request could not be completed."
            );
        }

        return data;

    }


    // =====================================================
    // DISPLAY HELPERS
    // =====================================================

    function money(amount, currency) {

        return new Intl.NumberFormat("en-US", {
            style: "currency",
            currency: currency.toUpperCase()
        }).format(amount / 100);

    }

    function showMessage(message, error = false) {

        const element = get("message");

        element.textContent = message;
        element.hidden = !message;

        element.classList.toggle(
            "gc-message-error",
            error
        );

    }

    function quantity() {

        const raw = quantityInput.value.trim();

        if (!/^[0-9]+$/.test(raw)) return null;

        const value = Number(raw);

        return Number.isSafeInteger(value)
            ? value
            : null;

    }

    function validQuantity() {

        const value = quantity();

        return (
            selected &&
            value !== null &&
            value >= selected.minimum &&
            value <= selected.maximum &&
            value !== selected.current
        );

    }

    function updateControls() {

        if (!selected) return;

        const value = quantity();

        quantityInput.disabled = busy || pending;

        get("minus").disabled = (
            busy || pending ||
            value === null ||
            value <= selected.minimum
        );

        get("plus").disabled = (
            busy || pending ||
            value === null ||
            value >= selected.maximum
        );

        previewButton.disabled = (
            busy || pending || !validQuantity()
        );

        confirmButton.disabled = (
            busy ||
            pending ||
            !executionEnabled ||
            !preview ||
            preview.requested_quantity !== value ||
            Date.now() >= preview.preview_expires_at * 1000
        );

        get("refresh").disabled = busy;

    }

    function clearPreview() {

        preview = null;

        clearInterval(expirationTimer);

        expirationTimer = null;

        get("preview").hidden = true;

        confirmButton.disabled = true;

        updateControls();

    }


    // =====================================================
    // PRICE PREVIEW EXPIRATION
    // =====================================================

    function updateExpiration() {

        if (!preview) return;

        const seconds = Math.max(
            0,
            Math.ceil(
                (
                    preview.preview_expires_at * 1000
                    - Date.now()
                ) / 1000
            )
        );

        if (seconds === 0) {

            get("expiration").textContent =
                "Price preview expired. Calculate a new adjustment.";

            confirmButton.disabled = true;

            clearInterval(expirationTimer);

            return;

        }

        const minutes = Math.floor(seconds / 60);

        const remainder = String(
            seconds % 60
        ).padStart(2, "0");

        get("expiration").textContent =
            `Price preview expires in ${minutes}:${remainder}`;

    }


    // =====================================================
    // ADJUSTMENT STATUS
    // =====================================================

    function displayStatus(data) {

        const change = data.change;

        pending = Boolean(data.pending);

        get("payment-link").hidden = true;
        get("payment-link").removeAttribute("href");

        get("pending").hidden = !pending;
        get("editor").hidden = pending;

        if (!change) {

            updateControls();
            return;

        }

        if (change.status === "completed") {

            if (data.current_quantity !== selected.current) {

                window.location.reload();
                return;

            }

        }

        if (pending) {

            clearPreview();

            const titles = {
                pending: "Adjustment pending",
                processing: "Processing adjustment",
                awaiting_payment: "Awaiting payment",
                requires_review: "Adjustment requires review"
            };

            get("status-title").textContent =
                titles[change.status] || "Adjustment pending";

            get("status-description").textContent =
                change.message ||
                "Your adjustment has not yet been fully confirmed.";

            if (change.payment_url) {

                try {

                    const url = new URL(change.payment_url);

                    if (
                        url.protocol === "https:" &&
                        url.hostname === "invoice.stripe.com"
                    ) {

                        get("payment-link").href = url.href;

                        get("payment-link").hidden = false;

                    }

                } catch {
                    // Do not display invalid payment URLs.
                }

            }

        } else if (change.status === "expired") {

            showMessage(
                "The previous adjustment expired. " +
                "You can calculate another adjustment."
            );

        }

        updateControls();

    }

    async function refreshStatus() {

        if (!selected || busy) return;

        const requestGeneration = generation;

        busy = true;

        updateControls();

        try {

            const data = await requestJSON(
                selected.statusUrl
            );

            if (requestGeneration !== generation) return;

            displayStatus(data);

        } catch (error) {

            if (requestGeneration !== generation) return;

            // Fail closed when the current adjustment
            // status cannot be determined.

            pending = true;

            get("editor").hidden = true;
            get("pending").hidden = false;

            get("status-title").textContent =
                "Status unavailable";

            get("status-description").textContent =
                "Refresh the status before making another adjustment.";

            showMessage(error.message, true);

        } finally {

            if (requestGeneration === generation) {

                busy = false;
                updateControls();

            }

        }

    }


    // =====================================================
    // OPEN MANAGE SEATS MODAL
    // =====================================================

    document.querySelectorAll("[data-manage-seats]")
        .forEach(button => {

            button.addEventListener("click", () => {

                if (button.disabled || dialog.open) return;

                generation++;

                selected = {
                    current: Number(button.dataset.current),
                    assigned: Number(button.dataset.assigned),
                    minimum: Math.max(
                        Number(button.dataset.minimum),
                        Number(button.dataset.assigned)
                    ),
                    maximum: Number(button.dataset.maximum),
                    previewUrl: button.dataset.previewUrl,
                    executeUrl: button.dataset.executeUrl,
                    statusUrl: button.dataset.statusUrl
                };

                busy = false;
                pending = false;

                clearPreview();
                showMessage("");

                get("product").textContent =
                    `${button.dataset.product} — ${button.dataset.plan}`;

                get("current").textContent = selected.current;

                get("assigned").textContent = selected.assigned;

                get("available").textContent = Math.max(
                    0,
                    selected.current - selected.assigned
                );

                quantityInput.min = selected.minimum;
                quantityInput.max = selected.maximum;
                quantityInput.value = selected.current;

                get("limits").textContent =
                    `${selected.minimum}–${selected.maximum} seats. ` +
                    "Assigned seats cannot be removed.";

                get("editor").hidden = false;
                get("pending").hidden = true;
                get("payment-link").hidden = true;

                dialog.showModal();

                refreshStatus();

            });

        });


    // =====================================================
    // QUANTITY CONTROLS
    // =====================================================

    quantityInput.addEventListener("input", () => {

        clearPreview();
        showMessage("");

    });

    get("minus").addEventListener("click", () => {

        if (!selected || busy || pending) return;

        quantityInput.value = Math.max(
            selected.minimum,
            (quantity() ?? selected.current) - 1
        );

        clearPreview();

    });

    get("plus").addEventListener("click", () => {

        if (!selected || busy || pending) return;

        quantityInput.value = Math.min(
            selected.maximum,
            (quantity() ?? selected.current) + 1
        );

        clearPreview();

    });


    // =====================================================
    // CALCULATE ADJUSTMENT
    // =====================================================

    previewButton.addEventListener("click", async () => {

        if (busy || pending || !validQuantity()) return;

        const requestGeneration = generation;

        const requestedQuantity = quantity();

        clearPreview();
        showMessage("");

        busy = true;

        previewButton.textContent = "Calculating...";

        updateControls();

        try {

            const url = new URL(
                selected.previewUrl,
                window.location.origin
            );

            url.searchParams.set(
                "quantity",
                requestedQuantity
            );

            const data = await requestJSON(url);

            if (requestGeneration !== generation) return;

            preview = data.preview;

            if (
                preview.current_quantity !== selected.current ||
                preview.requested_quantity !== requestedQuantity
            ) {

                clearPreview();

                throw new Error(
                    "The subscription quantity has changed. " +
                    "Refresh the billing page."
                );

            }

            const currency = preview.currency;

            const interval = preview.interval_count > 1

                ? ` / ${preview.interval_count} ${preview.interval}s`

                : ` / ${preview.interval}`;

            get("old-cost").textContent =
                money(
                    preview.current_recurring_amount,
                    currency
                ) + interval;

            get("new-cost").textContent =
                money(
                    preview.new_recurring_amount,
                    currency
                ) + interval;

            get("new-available").textContent =
                Math.max(
                    0,
                    preview.requested_quantity - selected.assigned
                );

            get("immediate").textContent =
                money(preview.immediate_amount, currency);

            get("renewal").textContent =
                preview.current_period_end

                    ? new Date(
                        preview.current_period_end * 1000
                    ).toLocaleDateString()

                    : "Unchanged";

            get("policy").textContent =
                preview.direction === "increase"

                    ? "Additional seats become available after " +
                      "successful payment. Your renewal date " +
                      "remains unchanged."

                    : "The reduction takes effect immediately. " +
                      "No prorated refund or credit is issued. " +
                      "Your next renewal uses the reduced quantity.";

            get("preview").hidden = false;

            updateExpiration();

            expirationTimer = setInterval(
                updateExpiration,
                1000
            );

        } catch (error) {

            if (requestGeneration !== generation) return;

            clearPreview();

            showMessage(error.message, true);

        } finally {

            if (requestGeneration === generation) {

                busy = false;

                previewButton.textContent =
                    "Calculate adjustment";

                updateControls();

            }

        }

    });


    // =====================================================
    // CONFIRM ADJUSTMENT
    // =====================================================

    confirmButton.addEventListener("click", async () => {

        if (
            !executionEnabled ||
            busy ||
            pending ||
            !preview ||
            preview.requested_quantity !== quantity() ||
            Date.now() >= preview.preview_expires_at * 1000
        ) return;

        const requestGeneration = generation;

        const confirmationToken = preview.confirmation_token;

        busy = true;

        updateControls();

        confirmButton.textContent = "Processing adjustment...";

        try {

            const data = await requestJSON(
                selected.executeUrl,
                {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": get("csrf").value
                    },
                    body: JSON.stringify({
                        confirmation_token: confirmationToken
                    })
                }
            );

            if (requestGeneration !== generation) return;

            clearPreview();

            const change = data.change;

            if (change.status === "completed") {

                window.location.reload();
                return;

            }

            displayStatus({
                change: change,
                current_quantity: change.current_quantity,
                pending: [
                    "pending",
                    "processing",
                    "awaiting_payment",
                    "requires_review"
                ].includes(change.status)
            });

        } catch (error) {

            if (requestGeneration !== generation) return;

            clearPreview();

            showMessage(error.message, true);

        } finally {

            if (requestGeneration === generation) {

                busy = false;

                confirmButton.textContent =
                    "Confirm adjustment";

                // Recheck the server before permitting
                // another adjustment.

                await refreshStatus();

            }

        }

    });


    // =====================================================
    // MODAL LIFECYCLE
    // =====================================================

    get("refresh").addEventListener(
        "click",
        refreshStatus
    );

    get("close").addEventListener("click", () => {

        if (!busy) dialog.close();

    });

    dialog.addEventListener("cancel", event => {

        if (busy) event.preventDefault();

    });

    dialog.addEventListener("close", () => {

        generation++;

        clearInterval(expirationTimer);

        expirationTimer = null;

        preview = null;
        selected = null;
        busy = false;
        pending = false;

    });

});
