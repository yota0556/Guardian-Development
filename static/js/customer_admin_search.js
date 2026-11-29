
(() => {

    "use strict";

    const form = document.getElementById("ca-search-form");
    const results = document.getElementById("ca-results");
    const count = document.getElementById("ca-result-count");
    const errorBox = document.getElementById("ca-search-error");

    if (!form || !results || !count || !errorBox) {
        return;
    }

    const search = document.getElementById("ca-search");
    const type = document.getElementById("ca-type");
    const status = document.getElementById("ca-status");
    const clear = document.getElementById("ca-clear-search");

    let timer = null;
    let controller = null;
    let requestNumber = 0;

    const searchUrl = form.dataset.searchUrl;

    function getParameters(page = 1) {

        const params = new URLSearchParams();

        const query = search.value.trim();

        if (query) {
            params.set("q", query);
        }

        if (type.value) {
            params.set("type", type.value);
        }

        if (status.value) {
            params.set("status", status.value);
        }

        if (page > 1) {
            params.set("page", String(page));
        }

        return params;

    }

    function updateBrowserUrl(params) {

        const url = new URL(form.action, window.location.origin);

        url.search = params.toString();

        window.history.replaceState(
            null,
            "",
            url.pathname + url.search
        );

    }

    function cancelSearch() {

        clearTimeout(timer);

        requestNumber++;

        if (controller) {
            controller.abort();
            controller = null;
        }

    }

    async function loadResults(page = 1) {

        cancelSearch();

        const currentRequest = requestNumber;

        controller = new AbortController();

        const params = getParameters(page);

        const url = new URL(
            searchUrl,
            window.location.origin
        );

        url.search = params.toString();

        results.classList.add("ca-loading");
        results.setAttribute("aria-busy", "true");

        errorBox.hidden = true;
        errorBox.textContent = "";

        count.textContent = "Searching...";

        try {

            const response = await fetch(url, {

                method: "GET",

                credentials: "same-origin",

                cache: "no-store",

                headers: {
                    "Accept": "application/json"
                },

                signal: controller.signal

            });

            if (response.redirected) {

                window.location.reload();
                return;

            }

            if (!response.ok) {

                throw new Error(
                    `Search failed (${response.status}).`
                );

            }

            const data = await response.json();

            if (currentRequest !== requestNumber) {
                return;
            }

            if (
                typeof data.html !== "string" ||
                !Number.isInteger(data.total) ||
                !Number.isInteger(data.page)
            ) {

                throw new Error(
                    "Invalid search response."
                );

            }

            results.innerHTML = data.html;

            count.textContent =
                `${data.total.toLocaleString()} matching accounts`;

            updateBrowserUrl(
                getParameters(data.page)
            );

        } catch (error) {

            if (
                error.name === "AbortError" ||
                currentRequest !== requestNumber
            ) {
                return;
            }

            errorBox.textContent =
                "Unable to update customer results. Please try again.";

            errorBox.hidden = false;

            count.textContent = "Search unavailable";

            console.error(
                "Guardian customer search:",
                error
            );

        } finally {

            if (currentRequest === requestNumber) {

                results.classList.remove("ca-loading");

                results.removeAttribute("aria-busy");

                controller = null;

            }

        }

    }

    function scheduleSearch() {

        cancelSearch();

        timer = setTimeout(() => {

            loadResults(1);

        }, 300);

    }

    search.addEventListener(
        "input",
        scheduleSearch
    );

    type.addEventListener("change", () => {

        loadResults(1);

    });

    status.addEventListener("change", () => {

        loadResults(1);

    });

    form.addEventListener("submit", event => {

        event.preventDefault();

        loadResults(1);

    });

    clear.addEventListener("click", () => {

        search.value = "";
        type.value = "";
        status.value = "";

        loadResults(1);

        search.focus();

    });

    results.addEventListener("click", event => {

        const link = event.target.closest(
            "a[data-page]"
        );

        if (!link) {
            return;
        }

        if (
            event.ctrlKey ||
            event.metaKey ||
            event.shiftKey ||
            event.altKey
        ) {
            return;
        }

        const page = Number(link.dataset.page);

        if (
            !Number.isInteger(page) ||
            page < 1
        ) {
            return;
        }

        event.preventDefault();

        loadResults(page);

    });

    window.addEventListener("popstate", () => {

        const params = new URLSearchParams(
            window.location.search
        );

        search.value = params.get("q") || "";
        type.value = params.get("type") || "";
        status.value = params.get("status") || "";

        const page = Number(
            params.get("page") || 1
        );

        loadResults(
            Number.isInteger(page) && page > 0
                ? page
                : 1
        );

    });

})();
