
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

    const dropdown = document.getElementById(
        "ca-suggestion-dropdown"
    );

    const suggestionList = document.getElementById(
        "ca-suggestions"
    );

    const viewAll = document.getElementById("ca-view-all");

    const searchUrl = form.dataset.searchUrl;
    const suggestionsUrl = form.dataset.suggestionsUrl;

    let tableTimer = null;
    let tableController = null;
    let tableRequest = 0;

    let suggestionTimer = null;
    let suggestionController = null;
    let suggestionRequest = 0;

    let suggestions = [];
    let activeIndex = -1;


    // =====================================================
    // Shared search parameters
    // =====================================================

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


    // =====================================================
    // Table search
    // =====================================================

    function cancelTableSearch() {

        clearTimeout(tableTimer);

        tableRequest++;

        if (tableController) {

            tableController.abort();
            tableController = null;

        }

    }

    function updateBrowserUrl(params) {

        const url = new URL(
            form.action,
            window.location.origin
        );

        url.search = params.toString();

        window.history.replaceState(
            null,
            "",
            url.pathname + url.search
        );

    }

    async function loadResults(page = 1) {

        cancelTableSearch();

        const currentRequest = tableRequest;

        tableController = new AbortController();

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

                signal: tableController.signal

            });

            if (currentRequest !== tableRequest) {
                return;
            }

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

            if (currentRequest !== tableRequest) {
                return;
            }

            if (
                typeof data.html !== "string" ||
                !Number.isInteger(data.total) ||
                !Number.isInteger(data.page)
            ) {

                throw new Error("Invalid search response.");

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
                currentRequest !== tableRequest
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

            if (currentRequest === tableRequest) {

                results.classList.remove("ca-loading");

                results.removeAttribute("aria-busy");

                tableController = null;

            }

        }

    }

    function scheduleTableSearch() {

        cancelTableSearch();

        tableTimer = setTimeout(() => {

            loadResults(1);

        }, 350);

    }


    // =====================================================
    // Autocomplete helpers
    // =====================================================

    function cancelSuggestions() {

        clearTimeout(suggestionTimer);

        suggestionRequest++;

        if (suggestionController) {

            suggestionController.abort();
            suggestionController = null;

        }

    }

    function closeSuggestions() {

        cancelSuggestions();

        dropdown.hidden = true;

        search.setAttribute(
            "aria-expanded",
            "false"
        );

        search.removeAttribute(
            "aria-activedescendant"
        );

        suggestions = [];
        activeIndex = -1;

        suggestionList.replaceChildren();

    }

    function openSuggestions() {

        dropdown.hidden = false;

        search.setAttribute(
            "aria-expanded",
            "true"
        );

    }

    function createElement(tag, className, text) {

        const element = document.createElement(tag);

        if (className) {
            element.className = className;
        }

        if (text !== undefined) {
            element.textContent = text;
        }

        return element;

    }

    function showSuggestionMessage(message) {

        suggestions = [];
        activeIndex = -1;

        search.removeAttribute(
            "aria-activedescendant"
        );

        suggestionList.replaceChildren(

            createElement(
                "div",
                "ca-suggestion-empty",
                message
            )

        );

        viewAll.hidden = true;

        openSuggestions();

    }


    // =====================================================
    // Suggestion selection
    // =====================================================

    function selectSuggestion(index) {

        const item = suggestions[index];

        if (!item || !item.url) {
            return;
        }

        const destination = new URL(
            item.url,
            window.location.origin
        );

        if (destination.origin !== window.location.origin) {
            return;
        }

        closeSuggestions();

        window.location.assign(destination.href);

    }

    function highlightSuggestion(index) {

        const options = suggestionList.querySelectorAll(
            ".ca-suggestion"
        );

        if (!options.length) {
            return;
        }

        activeIndex = Math.max(
            0,
            Math.min(index, options.length - 1)
        );

        options.forEach((option, i) => {

            const selected = i === activeIndex;

            option.classList.toggle(
                "ca-suggestion-selected",
                selected
            );

            option.setAttribute(
                "aria-selected",
                String(selected)
            );

        });

        const active = options[activeIndex];

        search.setAttribute(
            "aria-activedescendant",
            active.id
        );

        active.scrollIntoView({
            block: "nearest"
        });

    }


    // =====================================================
    // Render autocomplete results
    // =====================================================

    function renderSuggestions(data) {

        suggestions = Array.isArray(data.suggestions)
            ? data.suggestions
            : [];

        activeIndex = -1;

        search.removeAttribute(
            "aria-activedescendant"
        );

        suggestionList.replaceChildren();

        if (!suggestions.length) {

            showSuggestionMessage(
                "No matching accounts found."
            );

            return;

        }

        suggestions.forEach((item, index) => {

            const option = createElement(
                "div",
                "ca-suggestion"
            );

            option.id = `ca-suggestion-${index}`;

            option.setAttribute("role", "option");

            option.setAttribute(
                "aria-selected",
                "false"
            );

            const avatar = createElement(

                "div",

                "ca-suggestion-avatar",

                item.name
                    ? item.name.slice(0, 2).toUpperCase()
                    : "?"

            );

            const information = createElement(
                "div",
                "ca-suggestion-info"
            );

            const name = createElement(
                "strong",
                "",
                item.name
            );

            const detailParts = [item.type];

            if (item.type === "Employee" && item.company) {

                detailParts.push(item.company);

            } else if (item.username) {

                detailParts.push(`@${item.username}`);

            } else if (item.detail) {

                detailParts.push(item.detail);

            }

            const detail = createElement(

                "small",

                "",

                detailParts.filter(Boolean).join(" · ")

            );

            information.append(name, detail);

            if (
                item.target_type === "customer" &&
                item.detail
            ) {

                const email = createElement(
                    "small",
                    "",
                    item.detail
                );

                information.append(email);

            }

            let badgeClass = "ca-badge-warning";

            if (item.status === "Active") {

                badgeClass = "ca-badge-active";

            } else if (

                String(item.status).toLowerCase()
                    .includes("suspended") ||

                item.status === "Disabled"

            ) {

                badgeClass = "ca-badge-danger";

            }

            const badge = createElement(

                "span",

                `ca-badge ${badgeClass}`,

                item.status

            );

            const arrow = createElement(
                "span",
                "ca-suggestion-arrow",
                "›"
            );

            arrow.setAttribute("aria-hidden", "true");

            option.append(
                avatar,
                information,
                badge,
                arrow
            );

            option.addEventListener(
                "pointerdown",
                event => event.preventDefault()
            );

            option.addEventListener("click", () => {

                selectSuggestion(index);

            });

            suggestionList.append(option);

        });

        viewAll.hidden = false;

        viewAll.textContent =
            `View all ${Number(data.total || 0).toLocaleString()} matching accounts`;

        openSuggestions();

    }


    // =====================================================
    // Request autocomplete results
    // =====================================================

    async function loadSuggestions() {

        cancelSuggestions();

        if (
            search.value.trim().length < 2 ||
            document.activeElement !== search
        ) {

            closeSuggestions();
            return;

        }

        const currentRequest = suggestionRequest;

        suggestionController = new AbortController();

        const url = new URL(
            suggestionsUrl,
            window.location.origin
        );

        url.search = getParameters().toString();

        try {

            const response = await fetch(url, {

                method: "GET",

                credentials: "same-origin",

                cache: "no-store",

                headers: {
                    "Accept": "application/json"
                },

                signal: suggestionController.signal

            });

            if (currentRequest !== suggestionRequest) {
                return;
            }

            if (response.redirected) {

                closeSuggestions();
                window.location.reload();
                return;

            }

            if (!response.ok) {

                throw new Error(
                    `Autocomplete failed (${response.status}).`
                );

            }

            const data = await response.json();

            if (
                currentRequest !== suggestionRequest ||
                document.activeElement !== search
            ) {
                return;
            }

            renderSuggestions(data);

        } catch (error) {

            if (
                error.name === "AbortError" ||
                currentRequest !== suggestionRequest
            ) {
                return;
            }

            showSuggestionMessage(
                "Suggestions are temporarily unavailable."
            );

            console.error(
                "Guardian autocomplete:",
                error
            );

        } finally {

            if (currentRequest === suggestionRequest) {

                suggestionController = null;

            }

        }

    }

    function scheduleSuggestions() {

        closeSuggestions();

        if (search.value.trim().length < 2) {
            return;
        }

        suggestionTimer = setTimeout(() => {

            loadSuggestions();

        }, 250);

    }


    // =====================================================
    // Search input events
    // =====================================================

    search.addEventListener("input", () => {

        scheduleSuggestions();
        scheduleTableSearch();

    });

    search.addEventListener("focus", () => {

        if (search.value.trim().length >= 2) {

            scheduleSuggestions();

        }

    });

    search.addEventListener("keydown", event => {

        if (event.key === "Escape") {

            if (!dropdown.hidden) {

                event.preventDefault();
                closeSuggestions();

            }

            return;

        }

        if (dropdown.hidden || !suggestions.length) {
            return;
        }

        if (event.key === "ArrowDown") {

            event.preventDefault();

            highlightSuggestion(activeIndex + 1);

        } else if (event.key === "ArrowUp") {

            event.preventDefault();

            highlightSuggestion(

                activeIndex < 0
                    ? suggestions.length - 1
                    : activeIndex - 1

            );

        } else if (
            event.key === "Enter" &&
            activeIndex >= 0
        ) {

            event.preventDefault();

            selectSuggestion(activeIndex);

        }

    });


    // =====================================================
    // Close dropdown when leaving search
    // =====================================================

    document.addEventListener("pointerdown", event => {

        if (
            !event.target.closest(".ca-autocomplete")
        ) {

            closeSuggestions();

        }

    });

    document.addEventListener("focusin", event => {

        if (
            !event.target.closest(".ca-autocomplete")
        ) {

            closeSuggestions();

        }

    });


    // =====================================================
    // Filters and form actions
    // =====================================================

    type.addEventListener("change", () => {

        closeSuggestions();
        loadResults(1);

    });

    status.addEventListener("change", () => {

        closeSuggestions();
        loadResults(1);

    });

    form.addEventListener("submit", event => {

        event.preventDefault();

        closeSuggestions();
        loadResults(1);

    });

    viewAll.addEventListener("click", () => {

        closeSuggestions();
        loadResults(1);

    });

    clear.addEventListener("click", () => {

        closeSuggestions();

        search.value = "";
        type.value = "";
        status.value = "";

        loadResults(1);

        search.focus();

    });


    // =====================================================
    // Pagination
    // =====================================================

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

        closeSuggestions();
        loadResults(page);

    });


    // =====================================================
    // Browser navigation
    // =====================================================

    window.addEventListener("popstate", () => {

        closeSuggestions();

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
