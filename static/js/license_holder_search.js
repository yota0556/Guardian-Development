'use strict';

document.addEventListener('DOMContentLoaded', () => {

    const input = document.getElementById('license-holder-search');
    const wrapper = document.getElementById('license-holder-wrapper');
    const dropdown = document.getElementById('license-holder-suggestions');
    const hiddenValue = document.getElementById('license-holder-value');

    const selected = document.getElementById('license-holder-selected');
    const selectedName = document.getElementById('license-holder-selected-name');
    const selectedDetail = document.getElementById('license-holder-selected-detail');
    const selectedType = document.getElementById('license-holder-selected-type');

    const clearButton = document.getElementById('license-holder-clear');
    const announcement = document.getElementById('license-holder-announcement');

    const seats = document.getElementById('license-seat-count');
    const seatDescription = document.getElementById('license-seat-description');

    const form = document.getElementById('create-license-form');
    const submitButton = document.getElementById('create-license-submit');

    const endpoint = input?.dataset.searchUrl;

    if (
        !input ||
        !wrapper ||
        !dropdown ||
        !hiddenValue ||
        !selected ||
        !selectedName ||
        !selectedDetail ||
        !selectedType ||
        !clearButton ||
        !seats ||
        !seatDescription ||
        !form ||
        !submitButton ||
        !endpoint
    ) {
        return;
    }

    let timer;
    let controller;
    let generation = 0;


    // Create elements without injecting HTML.

    function element(tag, className, value) {

        const node = document.createElement(tag);

        node.className = className;

        if (value !== undefined) {
            node.textContent = value;
        }

        return node;
    }


    function announce(value) {

        if (announcement) {
            announcement.textContent = value;
        }
    }


    // Close the suggestion dropdown.

    function closeDropdown() {

        clearTimeout(timer);

        controller?.abort();

        generation++;

        dropdown.hidden = true;

        dropdown.replaceChildren();

        input.setAttribute('aria-expanded', 'false');
    }


    function showDropdown() {

        dropdown.hidden = false;

        input.setAttribute('aria-expanded', 'true');
    }


    function showMessage(value) {

        dropdown.replaceChildren(
            element(
                'div',
                'guardian-holder-message',
                value
            )
        );

        showDropdown();

        announce(value);
    }


    // Reset the selected license holder.

    function clearSelection() {

        hiddenValue.value = '';

        selected.hidden = true;

        selectedName.textContent = '';
        selectedDetail.textContent = '';
        selectedType.textContent = '';

        seats.readOnly = false;
        seats.max = '100000';
        seats.value = '1';

        seatDescription.textContent =
            'Personal licenses must have exactly one seat.';

        submitButton.disabled = true;

        input.setCustomValidity('');
    }


    // Select an account or company.

    function selectHolder(holder) {

        closeDropdown();

        hiddenValue.value = holder.value;

        input.value = holder.name;

        selectedName.textContent = holder.name;

        selectedDetail.textContent = holder.detail;

        selectedType.textContent = holder.type;

        selectedType.className = 'guardian-holder-type';

        selectedType.classList.add(
            holder.type === 'Company'
                ? 'guardian-holder-type-company'
                : 'guardian-holder-type-personal'
        );

        selected.hidden = false;

        input.setCustomValidity('');

        submitButton.disabled = false;


        // Personal licenses always have exactly one seat.

        if (holder.type === 'Personal') {

            seats.value = '1';
            seats.max = '1';
            seats.readOnly = true;

            seatDescription.textContent =
                'Personal accounts are limited to one seat.';

        } else {

            seats.readOnly = false;
            seats.max = '100000';

            seatDescription.textContent =
                'Set the number of employees who can receive access.';
        }

        announce(
            `${holder.name} selected as license holder.`
        );
    }


    // Render matching accounts.

    function renderResults(results) {

        if (!results.length) {

            showMessage('No matching accounts or companies found.');

            return;
        }

        dropdown.replaceChildren(
            element(
                'div',
                'guardian-holder-dropdown-heading',
                'Select a license holder'
            )
        );

        for (const holder of results) {

            const button = element(
                'button',
                'guardian-holder-option'
            );

            button.type = 'button';

            const avatar = element(
                'span',
                'guardian-holder-avatar',
                (holder.name || '?')
                    .charAt(0)
                    .toUpperCase()
            );

            if (holder.type === 'Company') {

                avatar.classList.add(
                    'guardian-holder-avatar-company'
                );
            }

            const identity = element(
                'span',
                'guardian-holder-identity'
            );

            identity.append(
                element(
                    'strong',
                    'guardian-holder-name',
                    holder.name
                ),

                element(
                    'span',
                    'guardian-holder-detail',
                    holder.detail
                )
            );

            const meta = element(
                'span',
                'guardian-holder-meta'
            );

            const type = element(
                'span',
                'guardian-holder-type',
                holder.type
            );

            type.classList.add(
                holder.type === 'Company'
                    ? 'guardian-holder-type-company'
                    : 'guardian-holder-type-personal'
            );

            meta.append(type);

            if (holder.status) {

                const status = element(
                    'span',
                    'guardian-holder-status',
                    holder.status
                );

                if (holder.status === 'Active') {

                    status.classList.add(
                        'guardian-holder-status-active'
                    );

                } else if (holder.status === 'Disabled') {

                    status.classList.add(
                        'guardian-holder-status-disabled'
                    );

                } else {

                    status.classList.add(
                        'guardian-holder-status-pending'
                    );
                }

                meta.append(status);
            }

            button.append(
                avatar,
                identity,
                meta
            );

            button.addEventListener('click', () => {

                selectHolder(holder);

                input.focus();
            });

            dropdown.append(button);
        }

        showDropdown();

        announce(
            `${results.length} matching license holders.`
        );
    }


    // Search the Guardian database.

    function scheduleSearch() {

        closeDropdown();

        const query = input.value.trim();

        if (hiddenValue.value) {
            return;
        }

        if (query.length < 2) {
            return;
        }

        const current = generation;

        timer = setTimeout(async () => {

            controller = new AbortController();

            showMessage('Searching Guardian accounts…');

            try {

                const url = new URL(
                    endpoint,
                    window.location.origin
                );

                url.searchParams.set('q', query);

                const response = await fetch(url, {

                    credentials: 'same-origin',

                    cache: 'no-store',

                    headers: {
                        'Accept': 'application/json'
                    },

                    signal: controller.signal
                });

                if (!response.ok) {

                    throw new Error('Account search failed');
                }

                const results = await response.json();

                if (!Array.isArray(results)) {

                    throw new Error('Invalid search response');
                }

                if (current === generation) {

                    renderResults(results);
                }

            } catch (error) {

                if (
                    error.name !== 'AbortError' &&
                    current === generation
                ) {

                    showMessage(
                        'Unable to search accounts. Please try again.'
                    );
                }
            }

        }, 300);
    }


    // Typing invalidates the previous selection.

    input.addEventListener('input', () => {

        clearSelection();

        scheduleSearch();
    });


    input.addEventListener('focus', () => {

        if (!hiddenValue.value) {

            scheduleSearch();
        }
    });


    // Clear the selected account.

    clearButton.addEventListener('click', () => {

        closeDropdown();

        clearSelection();

        input.value = '';

        input.focus();

        announce('License holder selection cleared.');
    });


    // Close when clicking outside.

    document.addEventListener('click', event => {

        if (!wrapper.contains(event.target)) {

            closeDropdown();
        }
    });


    wrapper.addEventListener('focusout', event => {

        if (!wrapper.contains(event.relatedTarget)) {

            closeDropdown();
        }
    });


    // Keyboard navigation.

    wrapper.addEventListener('keydown', event => {

        if (event.key === 'Escape') {

            event.preventDefault();

            input.focus();

            closeDropdown();

            return;
        }

        if (
            dropdown.hidden ||
            !['ArrowDown', 'ArrowUp'].includes(event.key)
        ) {
            return;
        }

        const buttons = Array.from(
            dropdown.querySelectorAll(
                '.guardian-holder-option'
            )
        );

        if (!buttons.length) {
            return;
        }

        event.preventDefault();

        const index = buttons.indexOf(
            document.activeElement
        );

        let next;

        if (event.key === 'ArrowDown') {

            next = (index + 1) % buttons.length;

        } else {

            next = index < 0
                ? buttons.length - 1
                : (index - 1 + buttons.length) % buttons.length;
        }

        buttons[next].focus();
    });


    // Prevent submission without a valid selection.

    form.addEventListener('submit', event => {

        closeDropdown();

        if (!hiddenValue.value) {

            event.preventDefault();

            input.setCustomValidity(
                'Select a license holder from the search results.'
            );

            input.reportValidity();

            input.focus();
        }
    });


    // Initialize the form.

    clearSelection();

});