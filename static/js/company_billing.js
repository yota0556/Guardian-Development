
"use strict";

document.addEventListener("DOMContentLoaded", () => {

    const billingPage = document.querySelector(
        ".gc-billing-page"
    );

    if (!billingPage) {
        return;
    }

    const checkoutForms = billingPage.querySelectorAll(
        ".gc-checkout-form"
    );


    // =====================================================
    // INITIALIZE COMPANY CHECKOUT FORM
    // =====================================================

    function initializeCheckoutForm(form) {

        const quantityInput = form.querySelector(
            ".gc-quantity-input"
        );

        const decreaseButton = form.querySelector(
            '[data-seat-action="decrease"]'
        );

        const increaseButton = form.querySelector(
            '[data-seat-action="increase"]'
        );

        const totalDisplay = form.querySelector(
            "[data-seat-total]"
        );

        const summaryDisplay = form.querySelector(
            "[data-seat-summary]"
        );

        const checkoutButton = form.querySelector(
            "[data-checkout-button]"
        );


        if (
            !quantityInput
            || !decreaseButton
            || !increaseButton
            || !totalDisplay
            || !summaryDisplay
            || !checkoutButton
        ) {

            return;

        }


        // Preserve the server's checkout readiness decision.

        const checkoutUnavailable = checkoutButton.disabled;


        // Read server-provided pricing configuration.

        const minimum = Number(quantityInput.min);

        const maximum = Number(quantityInput.max);

        const unitAmount = Number(form.dataset.unitAmount);

        const currency = (
            form.dataset.currency || "usd"
        ).toUpperCase();


        // Reject invalid pricing configuration.

        if (

            !Number.isSafeInteger(minimum)

            || !Number.isSafeInteger(maximum)

            || minimum < 1

            || maximum < minimum

            || !Number.isSafeInteger(unitAmount)

            || unitAmount <= 0

            || !Number.isSafeInteger(unitAmount * maximum)

        ) {

            checkoutButton.disabled = true;

            decreaseButton.disabled = true;

            increaseButton.disabled = true;

            quantityInput.disabled = true;

            console.error(
                "Invalid company pricing configuration."
            );

            return;

        }


        // =================================================
        // CURRENCY FORMATTING
        // =================================================

        let currencyFormatter;

        try {

            currencyFormatter = new Intl.NumberFormat(
                "en-US",
                {
                    style: "currency",
                    currency: currency
                }
            );

        } catch (error) {

            checkoutButton.disabled = true;

            console.error(
                "Invalid company pricing currency.",
                error
            );

            return;

        }


        function formatAmount(cents) {

            return currencyFormatter.format(
                cents / 100
            );

        }


        // =================================================
        // QUANTITY VALIDATION
        // =================================================

        function getQuantity() {

            const raw = quantityInput.value.trim();

            if (!/^[0-9]+$/.test(raw)) {

                return null;

            }

            const quantity = Number(raw);

            if (!Number.isSafeInteger(quantity)) {

                return null;

            }

            return quantity;

        }


        function isValidQuantity(quantity) {

            return (

                quantity !== null

                && quantity >= minimum

                && quantity <= maximum

            );

        }


        function normalizeQuantity() {

            let quantity = getQuantity();

            if (quantity === null) {

                quantity = minimum;

            }

            quantity = Math.max(
                minimum,
                Math.min(maximum, quantity)
            );

            quantityInput.value = String(quantity);

            return quantity;

        }


        // =================================================
        // UPDATE PRICING DISPLAY
        // =================================================

        function updatePricing() {

            const quantity = getQuantity();

            const valid = isValidQuantity(quantity);


            if (!valid) {

                totalDisplay.textContent = "—";

                summaryDisplay.textContent = (
                    `Enter ${minimum}–${maximum} seats`
                );

                quantityInput.setAttribute(
                    "aria-invalid",
                    "true"
                );

                quantityInput.setCustomValidity(
                    `Enter a whole number between ` +
                    `${minimum} and ${maximum}.`
                );

                checkoutButton.disabled = true;

                decreaseButton.disabled = (
                    quantity === null
                    || quantity <= minimum
                );

                increaseButton.disabled = (
                    quantity !== null
                    && quantity >= maximum
                );

                return;

            }


            quantityInput.removeAttribute(
                "aria-invalid"
            );

            quantityInput.setCustomValidity("");


            const total = unitAmount * quantity;


            totalDisplay.textContent = formatAmount(
                total
            );


            summaryDisplay.textContent = (

                `${quantity} × ${formatAmount(unitAmount)}`

            );


            decreaseButton.disabled = (
                quantity <= minimum
            );


            increaseButton.disabled = (
                quantity >= maximum
            );


            // Never override a server-disabled checkout.

            checkoutButton.disabled = checkoutUnavailable;

        }


        // =================================================
        // QUANTITY BUTTONS
        // =================================================

        decreaseButton.addEventListener("click", () => {

            const quantity = normalizeQuantity();

            quantityInput.value = String(

                Math.max(
                    minimum,
                    quantity - 1
                )

            );

            updatePricing();

        });


        increaseButton.addEventListener("click", () => {

            const quantity = normalizeQuantity();

            quantityInput.value = String(

                Math.min(
                    maximum,
                    quantity + 1
                )

            );

            updatePricing();

        });


        // =================================================
        // MANUAL QUANTITY ENTRY
        // =================================================

        quantityInput.addEventListener("input", () => {

            updatePricing();

        });


        quantityInput.addEventListener("change", () => {

            normalizeQuantity();

            updatePricing();

        });


        quantityInput.addEventListener("blur", () => {

            normalizeQuantity();

            updatePricing();

        });


        // =================================================
        // CHECKOUT SUBMISSION
        // =================================================

        form.addEventListener("submit", event => {

            if (checkoutUnavailable) {

                event.preventDefault();

                return;

            }


            const quantity = getQuantity();


            if (!isValidQuantity(quantity)) {

                event.preventDefault();

                updatePricing();

                quantityInput.reportValidity();

                return;

            }


            // Prevent accidental repeated submissions.

            checkoutButton.disabled = true;

            checkoutButton.textContent = (
                "Opening secure checkout..."
            );

        });


        // Restore the form if the browser returns
        // from Stripe using its back-forward cache.

        window.addEventListener("pageshow", event => {

            if (!event.persisted) {

                return;

            }

            checkoutButton.textContent = checkoutUnavailable

                ? "Checkout unavailable"

                : "Continue to checkout";

            updatePricing();

        });


        // Initialize the price display.

        normalizeQuantity();

        updatePricing();

    }


    // =====================================================
    // INITIALIZE ALL COMPANY PRICING PLANS
    // =====================================================

    checkoutForms.forEach(form => {

        initializeCheckoutForm(form);

    });

});
