
document.addEventListener("DOMContentLoaded", () => {

    const form = document.getElementById(
        "promotion-search-form"
    );

    const input = document.getElementById(
        "promotion-search"
    );

    const dropdown = document.getElementById(
        "promotion-suggestions"
    );

    const source = document.getElementById(
        "promotion-search-data"
    );

    // =====================================================
    // CONFIRM ADMINISTRATIVE ACTIONS
    // =====================================================

    document.querySelectorAll(
        "form[data-confirm]"
    ).forEach(actionForm => {

        actionForm.addEventListener("submit", event => {

            if (!window.confirm(
                actionForm.dataset.confirm
            )) {

                event.preventDefault();

            }

        });

    });

    if (!form || !input || !dropdown || !source) {

        return;

    }

    let promotions = [];

    try {

        promotions = JSON.parse(
            source.textContent
        );

    } catch (error) {

        console.error(
            "Unable to load promotion search data.",
            error
        );

        return;

    }

    let matches = [];

    let selectedIndex = -1;

    // =====================================================
    // DROPDOWN VISIBILITY
    // =====================================================

    function closeDropdown() {

        dropdown.hidden = true;

        input.setAttribute(
            "aria-expanded",
            "false"
        );

        input.removeAttribute(
            "aria-activedescendant"
        );

        selectedIndex = -1;

    }

    function openDropdown() {

        dropdown.hidden = false;

        input.setAttribute(
            "aria-expanded",
            "true"
        );

    }

    // =====================================================
    // SELECT PROMOTION
    // =====================================================

    function selectPromotion(promotion) {

        input.value = promotion.code;

        closeDropdown();

        form.requestSubmit();

    }

    // =====================================================
    // KEYBOARD SELECTION
    // =====================================================

    function updateSelection() {

        const items = dropdown.querySelectorAll(
            ".gp-suggestion"
        );

        items.forEach((item, index) => {

            const active = index === selectedIndex;

            item.classList.toggle(
                "selected",
                active
            );

            item.setAttribute(
                "aria-selected",
                String(active)
            );

            if (active) {

                input.setAttribute(
                    "aria-activedescendant",
                    item.id
                );

                item.scrollIntoView({

                    block: "nearest"

                });

            }

        });

    }

    // =====================================================
    // AUTOCOMPLETE RESULTS
    // =====================================================

    function renderSuggestions() {

        const query = input.value.trim().toLowerCase();

        dropdown.replaceChildren();

        selectedIndex = -1;

        input.removeAttribute(
            "aria-activedescendant"
        );

        if (!query) {

            closeDropdown();

            return;

        }

        matches = promotions.filter(promotion => {

            return (

                promotion.code.toLowerCase().includes(query)

                ||

                promotion.name.toLowerCase().includes(query)

            );

        }).sort((a, b) => {

            const aStarts = a.code.toLowerCase()
                .startsWith(query);

            const bStarts = b.code.toLowerCase()
                .startsWith(query);

            if (aStarts !== bStarts) {

                return aStarts ? -1 : 1;

            }

            return a.code.localeCompare(b.code);

        }).slice(0, 10);

        if (!matches.length) {

            const empty = document.createElement("div");

            empty.className = "gp-suggestion-empty";

            empty.textContent = "No matching promotions";

            dropdown.appendChild(empty);

            openDropdown();

            return;

        }

        matches.forEach((promotion, index) => {

            const item = document.createElement("div");

            item.className = "gp-suggestion";

            item.id = `promotion-option-${index}`;

            item.setAttribute("role", "option");

            item.setAttribute("aria-selected", "false");

            const details = document.createElement("div");

            details.className = "gp-suggestion-details";

            const code = document.createElement("strong");

            code.textContent = promotion.code;

            const name = document.createElement("small");

            name.textContent = promotion.name;

            details.append(code, name);

            const meta = document.createElement("div");

            meta.className = "gp-suggestion-meta";

            const discount = document.createElement("span");

            discount.textContent = promotion.discount;

            const status = document.createElement("small");

            status.textContent = promotion.status;

            meta.append(discount, status);

            item.append(details, meta);

            item.addEventListener("click", () => {

                selectPromotion(promotion);

            });

            item.addEventListener("mouseenter", () => {

                selectedIndex = index;

                updateSelection();

            });

            dropdown.appendChild(item);

        });

        openDropdown();

    }

    // =====================================================
    // SEARCH EVENTS
    // =====================================================

    input.addEventListener(
        "input",
        renderSuggestions
    );

    input.addEventListener(
        "focus",
        renderSuggestions
    );

    input.addEventListener("keydown", event => {

        if (event.key === "Escape") {

            closeDropdown();

            return;

        }

        if (dropdown.hidden || !matches.length) {

            return;

        }

        if (event.key === "ArrowDown") {

            event.preventDefault();

            selectedIndex = (

                selectedIndex + 1

            ) % matches.length;

            updateSelection();

        } else if (event.key === "ArrowUp") {

            event.preventDefault();

            selectedIndex = selectedIndex <= 0

                ? matches.length - 1

                : selectedIndex - 1;

            updateSelection();

        } else if (

            event.key === "Enter"

            && selectedIndex >= 0

        ) {

            event.preventDefault();

            selectPromotion(
                matches[selectedIndex]
            );

        }

    });

    document.addEventListener("click", event => {

        if (

            !input.contains(event.target)

            && !dropdown.contains(event.target)

        ) {

            closeDropdown();

        }

    });

    form.addEventListener("focusout", event => {

        if (!form.contains(event.relatedTarget)) {

            closeDropdown();

        }

    });

    // =====================================================
    // AUTOMATIC FILTER SUBMISSION
    // =====================================================

    form.querySelectorAll("select").forEach(select => {

        select.addEventListener("change", () => {

            closeDropdown();

            form.requestSubmit();

        });

    });

});
