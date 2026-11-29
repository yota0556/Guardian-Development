"use strict";

document.addEventListener("DOMContentLoaded", () => {

    const container = document.getElementById(
        "gam-search-container"
    );

    const input = document.getElementById(
        "gam-search-input"
    );

    const dropdown = document.getElementById(
        "gam-search-suggestions"
    );

    if (!container || !input || !dropdown) {
        return;
    }

    const form = input.closest("form");

    const endpoint = container.dataset.suggestionsUrl;

    if (!form || !endpoint) {
        return;
    }

    let debounceTimer = null;
    let controller = null;
    let generation = 0;
    let suggestions = [];
    let activeIndex = -1;


    // =====================================================
    // CLOSE SUGGESTIONS
    // =====================================================

    function closeSuggestions() {

        generation++;

        clearTimeout(debounceTimer);

        if (controller) {
            controller.abort();
            controller = null;
        }

        dropdown.hidden = true;
        dropdown.replaceChildren();

        suggestions = [];
        activeIndex = -1;

        input.setAttribute("aria-expanded", "false");

        input.removeAttribute("aria-activedescendant");

    }


    // =====================================================
    // SELECT SUGGESTION
    // =====================================================

    function selectSuggestion(index) {

        const suggestion = suggestions[index];

        if (!suggestion) {
            return;
        }

        input.value = suggestion.value;

        closeSuggestions();

        form.requestSubmit();

    }


    // =====================================================
    // KEYBOARD SELECTION
    // =====================================================

    function setActiveIndex(index) {

        if (!suggestions.length) {
            return;
        }

        activeIndex = (
            index + suggestions.length
        ) % suggestions.length;

        const options = dropdown.querySelectorAll(
            ".gam-search-option"
        );

        options.forEach((option, position) => {

            const selected = position === activeIndex;

            option.classList.toggle(
                "active",
                selected
            );

            option.setAttribute(
                "aria-selected",
                String(selected)
            );

            if (selected) {

                input.setAttribute(
                    "aria-activedescendant",
                    option.id
                );

                option.scrollIntoView({
                    block: "nearest"
                });

            }

        });

    }


    // =====================================================
    // RENDER SUGGESTIONS
    // =====================================================

    function renderSuggestions(items) {

        dropdown.replaceChildren();

        suggestions = items;
        activeIndex = -1;

        input.removeAttribute("aria-activedescendant");

        if (!items.length) {

            const empty = document.createElement("div");

            empty.className = "gam-search-empty";

            empty.textContent = "No matching suggestions";

            dropdown.appendChild(empty);

        } else {

            items.forEach((item, index) => {

                const option = document.createElement("div");

                option.className = "gam-search-option";

                option.id = `gam-search-option-${index}`;

                option.setAttribute("role", "option");

                option.setAttribute(
                    "aria-selected",
                    "false"
                );

                const information = document.createElement("div");

                information.className = "gam-search-information";

                const value = document.createElement("strong");

                value.textContent = item.value;

                information.appendChild(value);

                if (item.description) {

                    const description = document.createElement("small");

                    description.textContent = item.description;

                    information.appendChild(description);

                }

                const category = document.createElement("span");

                category.className = "gam-search-category";

                category.textContent = item.category;

                option.appendChild(information);

                option.appendChild(category);

                option.addEventListener("mousedown", event => {

                    event.preventDefault();

                });

                option.addEventListener("click", () => {

                    selectSuggestion(index);

                });

                dropdown.appendChild(option);

            });

        }

        dropdown.hidden = false;

        input.setAttribute("aria-expanded", "true");

    }


    // =====================================================
    // FETCH SUGGESTIONS
    // =====================================================

    async function fetchSuggestions() {

        const query = input.value.trim();

        if (query.length < 2) {

            closeSuggestions();

            return;

        }

        if (controller) {
            controller.abort();
        }

        controller = new AbortController();

        const requestGeneration = ++generation;

        const url = new URL(
            endpoint,
            window.location.origin
        );

        const formData = new FormData(form);

        url.searchParams.set("q", query);

        url.searchParams.set(
            "tab",
            formData.get("tab") || "sessions"
        );

        url.searchParams.set(
            "status",
            formData.get("status") || "all"
        );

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

            if (!response.ok) {

                throw new Error(
                    `HTTP ${response.status}`
                );

            }

            const data = await response.json();

            if (
                requestGeneration !== generation ||
                input.value.trim() !== query ||
                document.activeElement !== input
            ) {
                return;
            }

            renderSuggestions(
                Array.isArray(data.suggestions)
                    ? data.suggestions
                    : []
            );

        } catch (error) {

            if (
                error.name === "AbortError" ||
                requestGeneration !== generation
            ) {
                return;
            }

            closeSuggestions();

        }

    }


    // =====================================================
    // DEBOUNCED SEARCH
    // =====================================================

    function scheduleSearch() {

        closeSuggestions();

        if (input.value.trim().length < 2) {
            return;
        }

        debounceTimer = setTimeout(
            fetchSuggestions,
            250
        );

    }

    input.addEventListener("input", scheduleSearch);

    input.addEventListener("focus", scheduleSearch);


    // =====================================================
    // KEYBOARD NAVIGATION
    // =====================================================

    input.addEventListener("keydown", event => {

        if (event.key === "Escape") {

            closeSuggestions();

            return;

        }

        if (dropdown.hidden || !suggestions.length) {
            return;
        }

        if (event.key === "ArrowDown") {

            event.preventDefault();

            setActiveIndex(activeIndex + 1);

        } else if (event.key === "ArrowUp") {

            event.preventDefault();

            setActiveIndex(
                activeIndex === -1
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
    // FILTER CHANGES
    // =====================================================

    form.querySelectorAll("select").forEach(select => {

        select.addEventListener("change", () => {

            closeSuggestions();

        });

    });


    // =====================================================
    // DISMISSAL
    // =====================================================

    input.addEventListener("blur", () => {

        closeSuggestions();

    });

    document.addEventListener("pointerdown", event => {

        if (!container.contains(event.target)) {

            closeSuggestions();

        }

    });

    form.addEventListener("submit", () => {

        closeSuggestions();

    });

});