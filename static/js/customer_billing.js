
"use strict";

document.addEventListener("DOMContentLoaded", () => {

    const billingPage = document.querySelector(
        ".gb-billing-page"
    );

    if (!billingPage) {
        return;
    }

    const suggestionsUrl = billingPage.dataset.suggestionsUrl;

    if (!suggestionsUrl) {
        return;
    }

    const statusFilter = document.getElementById(
        "gb-subscription-status"
    );

    const searchInputs = billingPage.querySelectorAll(
        "input[data-search-type]"
    );

    const DEBOUNCE_DELAY = 300;
    const MIN_SEARCH_LENGTH = 2;


    // =====================================================
    // SEARCH AUTOCOMPLETE
    // =====================================================

    function initializeAutocomplete(input) {

        const form = input.closest("form");

        const dropdown = document.getElementById(
            input.dataset.suggestionsTarget
        );

        const searchType = input.dataset.searchType;

        if (!form || !dropdown) {
            return;
        }

        let debounceTimer = null;
        let activeController = null;
        let selectedIndex = -1;
        let suggestions = [];
        let requestVersion = 0;


        // Accessibility attributes.

        input.setAttribute("role", "combobox");
        input.setAttribute("aria-autocomplete", "list");
        input.setAttribute("aria-expanded", "false");
        input.setAttribute("aria-controls", dropdown.id);

        dropdown.setAttribute("role", "listbox");


        // =================================================
        // DROPDOWN MANAGEMENT
        // =================================================

        function closeDropdown() {

            dropdown.hidden = true;

            dropdown.replaceChildren();

            suggestions = [];

            selectedIndex = -1;

            input.setAttribute(
                "aria-expanded",
                "false"
            );

            input.removeAttribute(
                "aria-activedescendant"
            );

        }


        function openDropdown() {

            dropdown.hidden = false;

            input.setAttribute(
                "aria-expanded",
                "true"
            );

        }


        function cancelPendingRequest() {

            requestVersion += 1;

            if (debounceTimer !== null) {

                clearTimeout(debounceTimer);

                debounceTimer = null;

            }

            if (activeController) {

                activeController.abort();

                activeController = null;

            }

        }


        function dismissDropdown() {

            cancelPendingRequest();

            closeDropdown();

        }


        // =================================================
        // SELECT A SUGGESTION
        // =================================================

        function selectSuggestion(suggestion) {

            if (!suggestion) {
                return;
            }

            input.value = suggestion.value;

            dismissDropdown();

            form.requestSubmit();

        }


        // =================================================
        // KEYBOARD SELECTION
        // =================================================

        function updateSelection(index) {

            const options = dropdown.querySelectorAll(
                ".gb-suggestion"
            );

            if (!options.length) {
                return;
            }

            selectedIndex = Math.max(
                0,
                Math.min(index, options.length - 1)
            );

            options.forEach((option, optionIndex) => {

                const selected = (
                    optionIndex === selectedIndex
                );

                option.classList.toggle(
                    "is-selected",
                    selected
                );

                option.setAttribute(
                    "aria-selected",
                    selected ? "true" : "false"
                );

            });

            const selectedOption = options[selectedIndex];

            input.setAttribute(
                "aria-activedescendant",
                selectedOption.id
            );

            selectedOption.scrollIntoView({
                block: "nearest"
            });

        }


        // =================================================
        // RENDER AUTOCOMPLETE RESULTS
        // =================================================

        function renderSuggestions(results) {

            dropdown.replaceChildren();

            selectedIndex = -1;

            input.removeAttribute(
                "aria-activedescendant"
            );

            suggestions = Array.isArray(results)
                ? results.filter(item => (
                    item
                    && typeof item.value === "string"
                    && typeof item.label === "string"
                )).slice(0, 8)
                : [];

            if (!suggestions.length) {

                const empty = document.createElement("div");

                empty.className = "gb-suggestion-empty";

                empty.textContent = "No matching suggestions.";

                empty.setAttribute("role", "status");

                dropdown.appendChild(empty);

                openDropdown();

                return;

            }

            suggestions.forEach((suggestion, index) => {

                const option = document.createElement("div");

                option.className = "gb-suggestion";

                option.id = `${dropdown.id}-option-${index}`;

                option.setAttribute("role", "option");

                option.setAttribute(
                    "aria-selected",
                    "false"
                );


                // Search icon.

                const icon = document.createElement("span");

                icon.className = "gb-suggestion-icon";

                icon.setAttribute("aria-hidden", "true");

                icon.textContent = "⌕";


                // Suggestion text.

                const content = document.createElement("span");

                content.className = "gb-suggestion-content";

                const label = document.createElement("strong");

                label.textContent = suggestion.label;

                content.appendChild(label);

                if (suggestion.detail) {

                    const detail = document.createElement("small");

                    detail.textContent = suggestion.detail;

                    content.appendChild(detail);

                }

                option.appendChild(icon);

                option.appendChild(content);


                // Preserve input focus when selecting.

                option.addEventListener("mousedown", event => {

                    event.preventDefault();

                });

                option.addEventListener("click", () => {

                    selectSuggestion(suggestion);

                });

                option.addEventListener("mouseenter", () => {

                    updateSelection(index);

                });

                dropdown.appendChild(option);

            });

            openDropdown();

        }


        // =================================================
        // REQUEST AUTOCOMPLETE RESULTS
        // =================================================

        async function fetchSuggestions(query) {

            if (query.length < MIN_SEARCH_LENGTH) {

                dismissDropdown();

                return;

            }

            if (activeController) {

                activeController.abort();

            }

            const controller = new AbortController();

            activeController = controller;

            const version = ++requestVersion;

            const url = new URL(
                suggestionsUrl,
                window.location.origin
            );

            url.searchParams.set("q", query);

            url.searchParams.set("type", searchType);

            if (
                searchType === "subscriptions"
                && statusFilter
            ) {

                url.searchParams.set(
                    "status",
                    statusFilter.value
                );

            }

            try {

                const response = await fetch(url.toString(), {

                    method: "GET",

                    credentials: "same-origin",

                    cache: "no-store",

                    headers: {
                        "Accept": "application/json"
                    },

                    signal: controller.signal

                });

                if (!response.ok) {

                    throw new Error(
                        `Autocomplete returned ${response.status}`
                    );

                }

                const data = await response.json();


                // Ignore stale responses.

                if (
                    version !== requestVersion
                    || input.value.trim() !== query
                    || document.activeElement !== input
                ) {

                    return;

                }

                renderSuggestions(data.suggestions);

            } catch (error) {

                if (error.name === "AbortError") {

                    return;

                }

                if (version === requestVersion) {

                    closeDropdown();

                }

                console.warn(
                    "Billing autocomplete unavailable.",
                    error
                );

            } finally {

                if (activeController === controller) {

                    activeController = null;

                }

            }

        }


        // =================================================
        // DEBOUNCED SEARCH
        // =================================================

        function scheduleSearch() {

            cancelPendingRequest();

            closeDropdown();

            const query = input.value.trim();

            if (query.length < MIN_SEARCH_LENGTH) {

                return;

            }

            debounceTimer = setTimeout(() => {

                debounceTimer = null;

                fetchSuggestions(query);

            }, DEBOUNCE_DELAY);

        }


        // =================================================
        // INPUT EVENTS
        // =================================================

        input.addEventListener("input", () => {

            scheduleSearch();

        });

        input.addEventListener("focus", () => {

            if (
                input.value.trim().length
                >= MIN_SEARCH_LENGTH
            ) {

                scheduleSearch();

            }

        });


        // =================================================
        // KEYBOARD NAVIGATION
        // =================================================

        input.addEventListener("keydown", event => {

            if (event.key === "Escape") {

                dismissDropdown();

                return;

            }

            if (event.key === "Tab") {

                dismissDropdown();

                return;

            }

            if (
                dropdown.hidden
                || !suggestions.length
            ) {

                return;

            }

            if (event.key === "ArrowDown") {

                event.preventDefault();

                updateSelection(selectedIndex + 1);

            } else if (event.key === "ArrowUp") {

                event.preventDefault();

                updateSelection(
                    selectedIndex < 0
                        ? suggestions.length - 1
                        : selectedIndex - 1
                );

            } else if (
                event.key === "Enter"
                && selectedIndex >= 0
            ) {

                event.preventDefault();

                selectSuggestion(
                    suggestions[selectedIndex]
                );

            }

        });


        // =================================================
        // CLOSE WHEN CLICKING OUTSIDE
        // =================================================

        document.addEventListener("pointerdown", event => {

            if (
                event.target !== input
                && !dropdown.contains(event.target)
            ) {

                dismissDropdown();

            }

        });

        input.addEventListener("blur", () => {

            dismissDropdown();

        });

        form.addEventListener("submit", () => {

            dismissDropdown();

        });

    }


    // Initialize both search fields.

    searchInputs.forEach(input => {

        initializeAutocomplete(input);

    });


    // =====================================================
    // AUTOMATIC STATUS FILTER SUBMISSION
    // =====================================================

    if (statusFilter) {

        statusFilter.addEventListener("change", () => {

            const form = statusFilter.closest("form");

            if (!form) {
                return;
            }

            const pageInput = form.querySelector(
                'input[name="page"]'
            );

            if (pageInput) {

                pageInput.value = "1";

            }

            form.requestSubmit();

        });

    }

});
