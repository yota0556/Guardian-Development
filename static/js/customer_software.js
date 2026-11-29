
"use strict";

document.addEventListener("DOMContentLoaded", () => {

    const softwarePage = document.querySelector(
        ".gs-software-page"
    );

    if (!softwarePage) {
        return;
    }

    const suggestionsUrl = softwarePage.dataset.suggestionsUrl;

    const form = document.getElementById(
        "gs-search-form"
    );

    const input = document.getElementById(
        "gs-software-search"
    );

    const dropdown = document.getElementById(
        "gs-software-suggestions"
    );

    const licenseFilter = document.getElementById(
        "gs-license-filter"
    );

    if (
        !suggestionsUrl
        || !form
        || !input
        || !dropdown
    ) {
        return;
    }


    // =====================================================
    // CONFIGURATION
    // =====================================================

    const DEBOUNCE_DELAY = 300;

    const MIN_SEARCH_LENGTH = 2;

    const MAX_SUGGESTIONS = 8;

    let debounceTimer = null;

    let activeController = null;

    let requestVersion = 0;

    let selectedIndex = -1;

    let suggestions = [];


    // =====================================================
    // ACCESSIBILITY
    // =====================================================

    input.setAttribute("role", "combobox");

    input.setAttribute("aria-autocomplete", "list");

    input.setAttribute("aria-expanded", "false");

    input.setAttribute("aria-controls", dropdown.id);

    dropdown.setAttribute("role", "listbox");


    // =====================================================
    // DROPDOWN MANAGEMENT
    // =====================================================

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


    // =====================================================
    // SEARCH SUBMISSION
    // =====================================================

    function submitSearch() {

        const pageInput = form.querySelector(
            'input[name="page"]'
        );

        if (pageInput) {

            pageInput.value = "1";

        }

        dismissDropdown();

        form.requestSubmit();

    }


    function selectSuggestion(suggestion) {

        if (!suggestion) {

            return;

        }

        input.value = suggestion.value;

        submitSearch();

    }


    // =====================================================
    // KEYBOARD SELECTION
    // =====================================================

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


    // =====================================================
    // RENDER AUTOCOMPLETE SUGGESTIONS
    // =====================================================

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

            )).slice(0, MAX_SUGGESTIONS)

            : [];


        if (!suggestions.length) {

            const empty = document.createElement("div");

            empty.className = "gb-suggestion-empty";

            empty.textContent = "No matching software.";

            empty.setAttribute("role", "status");

            dropdown.appendChild(empty);

            openDropdown();

            return;

        }


        suggestions.forEach((suggestion, index) => {

            const option = document.createElement("div");

            option.className = "gb-suggestion";

            option.id = `gs-suggestion-${index}`;

            option.setAttribute("role", "option");

            option.setAttribute(
                "aria-selected",
                "false"
            );


            // Product icon.

            const icon = document.createElement("span");

            icon.className = "gb-suggestion-icon";

            icon.setAttribute("aria-hidden", "true");

            icon.textContent = "◇";


            // Product information.

            const content = document.createElement("span");

            content.className = "gb-suggestion-content";

            const label = document.createElement("strong");

            label.textContent = suggestion.label;

            content.appendChild(label);


            // License information.

            if (suggestion.detail) {

                const detail = document.createElement("small");

                detail.textContent = suggestion.detail;

                content.appendChild(detail);

            }


            option.appendChild(icon);

            option.appendChild(content);


            // Prevent premature input blur.

            option.addEventListener("mousedown", event => {

                event.preventDefault();

            });


            // Select suggestion.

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


    // =====================================================
    // FETCH SOFTWARE SUGGESTIONS
    // =====================================================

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

        url.searchParams.set(

            "kind",

            licenseFilter
                ? licenseFilter.value
                : "all"

        );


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

                    `Software autocomplete returned ${response.status}`

                );

            }


            const data = await response.json();


            // Ignore stale or outdated responses.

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

                "Software autocomplete unavailable.",

                error

            );


        } finally {

            if (activeController === controller) {

                activeController = null;

            }

        }

    }


    // =====================================================
    // DEBOUNCED SEARCH
    // =====================================================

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


    // =====================================================
    // INPUT EVENTS
    // =====================================================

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


    // =====================================================
    // KEYBOARD NAVIGATION
    // =====================================================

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


    // =====================================================
    // DISMISS AUTOCOMPLETE
    // =====================================================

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


    // =====================================================
    // AUTOMATIC LICENSE FILTER
    // =====================================================

    if (licenseFilter) {

        licenseFilter.addEventListener("change", () => {

            submitSearch();

        });

    }

});
