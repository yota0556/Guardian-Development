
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
    // RECURRING PRICE VALIDATION
    // =====================================================

    function validateRecurringPricing(data) {

        const fields = [

            "current_recurring_base_amount",

            "current_recurring_discount",

            "current_recurring_amount",

            "new_recurring_base_amount",

            "new_recurring_discount",

            "new_recurring_amount",

            "immediate_amount"

        ];

        for (const field of fields) {

            if (

                !Number.isSafeInteger(data[field]) ||

                data[field] < 0

            ) {

                throw new Error(

                    "Unable to verify subscription pricing. " +
                    "Please calculate another adjustment."

                );

            }

        }

        if (

            data.current_recurring_base_amount !==

            data.current_recurring_amount +
            data.current_recurring_discount

        ) {

            throw new Error(
                "Current recurring pricing could not be verified."
            );

        }

        if (

            data.new_recurring_base_amount !==

            data.new_recurring_amount +
            data.new_recurring_discount

        ) {

            throw new Error(
                "New recurring pricing could not be verified."
            );

        }

        if (

            data.recurring_amount_is_base_price !== false ||

            data.recurring_preview_source !== "stripe"

        ) {

            throw new Error(

                "Discounted recurring pricing is unavailable. " +
                "Please try again shortly."

            );

        }

        if (

            typeof data.currency !== "string" ||

            !/^[a-zA-Z]{3}$/.test(data.currency)

        ) {

            throw new Error(
                "Invalid billing currency."
            );

        }

        if (

            !Number.isSafeInteger(data.preview_expires_at) ||

            data.preview_expires_at * 1000 <= Date.now() ||

            typeof data.confirmation_token !== "string" ||

            !data.confirmation_token

        ) {

            throw new Error(
                "The price preview is invalid or has expired."
            );

        }

    }


    // =====================================================
    // DISPLAY RECURRING PRICING
    // =====================================================

    function displayRecurringPricing(data) {

        const currency = data.currency;

        const interval = data.interval_count > 1

            ? ` / ${data.interval_count} ${data.interval}s`

            : ` / ${data.interval}`;

        get("old-cost").textContent =

            money(

                data.current_recurring_amount,

                currency

            ) + interval;


        get("new-base").textContent =

            money(

                data.new_recurring_base_amount,

                currency

            ) + interval;


        const discountElement = get("recurring-discount");

        discountElement.textContent =

            data.new_recurring_discount > 0

                ? "−" + money(

                    data.new_recurring_discount,

                    currency

                ) + interval

                : money(0, currency) + interval;


        discountElement.classList.toggle(

            "gc-seat-discount-active",

            data.new_recurring_discount > 0

        );


        get("new-cost").textContent =

            money(

                data.new_recurring_amount,

                currency

            ) + interval;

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

            get("payment-link").hidden = true;

            get("payment-link").removeAttribute("href");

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

                get("payment-link").removeAttribute("href");

                previewButton.textContent =

                    "Calculate adjustment";

                confirmButton.textContent =

                    "Confirm adjustment";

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

        showMessage("");

    });


    get("plus").addEventListener("click", () => {

        if (!selected || busy || pending) return;

        quantityInput.value = Math.min(

            selected.maximum,

            (quantity() ?? selected.current) + 1

        );

        clearPreview();

        showMessage("");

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

            const result = data.preview;

            if (!result) {

                throw new Error(
                    "No adjustment preview was returned."
                );

            }

            if (

                result.current_quantity !== selected.current ||

                result.requested_quantity !== requestedQuantity

            ) {

                throw new Error(

                    "The subscription quantity has changed. " +

                    "Refresh the billing page."

                );

            }


            // =============================================
            // VALIDATE DISCOUNTED RECURRING PRICING
            // =============================================

            validateRecurringPricing(result);

            displayRecurringPricing(result);

            const currency = result.currency;


            // =============================================
            // AVAILABLE SEATS
            // =============================================

            get("new-available").textContent =

                Math.max(

                    0,

                    result.requested_quantity - selected.assigned

                );


            // =============================================
            // IMMEDIATE CHARGE
            // =============================================

            get("immediate").textContent =

                money(result.immediate_amount, currency);


            // =============================================
            // RENEWAL DATE
            // =============================================

            get("renewal").textContent =

                result.current_period_end

                    ? new Date(

                        result.current_period_end * 1000

                    ).toLocaleDateString()

                    : "Unchanged";


            // =============================================
            // ADJUSTMENT POLICY
            // =============================================

            if (result.direction === "increase") {

                if (result.immediate_amount === 0) {

                    get("policy").textContent =

                        "No immediate payment is required. " +

                        "Additional seats become available after " +

                        "Stripe confirms the adjustment. " +

                        "Your renewal date remains unchanged.";

                } else {

                    get("policy").textContent =

                        "Additional seats become available after " +

                        "successful payment. Your renewal date " +

                        "remains unchanged.";

                }

            } else {

                get("policy").textContent =

                    "The reduction takes effect immediately. " +

                    "No prorated refund or credit is issued. " +

                    "Your next renewal uses the reduced quantity.";

            }


            // =============================================
            // ACTIVATE VERIFIED PREVIEW
            // =============================================

            preview = result;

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
