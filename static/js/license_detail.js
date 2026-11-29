document.addEventListener("DOMContentLoaded", function () {

    const kind = document.getElementById("license-kind");

    const expires = document.getElementById("license-expires");

    if (!kind || !expires) {
        return;
    }

    const expirationRequired = new Set([
        "subscription",
        "trial",
        "tester"
    ]);

    const expirationForbidden = new Set([
        "lifetime",
        "developer"
    ]);

    let previousExpiration = expires.value;

    function updateExpirationField() {

        const selectedKind = kind.value;

        if (expirationForbidden.has(selectedKind)) {

            if (expires.value) {
                previousExpiration = expires.value;
            }

            expires.value = "";

            expires.required = false;

            expires.disabled = true;

        } else {

            const wasDisabled = expires.disabled;

            expires.disabled = false;

            expires.required = expirationRequired.has(
                selectedKind
            );

            if (
                wasDisabled &&
                !expires.value &&
                previousExpiration
            ) {
                expires.value = previousExpiration;
            }

        }

    }

    kind.addEventListener(
        "change",
        updateExpirationField
    );

    expires.addEventListener("input", function () {

        previousExpiration = expires.value;

    });

    updateExpirationField();

});