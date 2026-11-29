
document.addEventListener('DOMContentLoaded', () => {

    'use strict';

    const root = document.querySelector('.gl-license-page');

    if (!root) return;

    const SEARCH_DELAY = 250;


    // =====================================================
    // SHARED HELPERS
    // =====================================================

    function element(tag, className, content) {

        const node = document.createElement(tag);

        if (className) {
            node.className = className;
        }

        if (content !== undefined) {
            node.textContent = content;
        }

        return node;

    }


    function button(label, className, callback) {

        const node = element(
            'button',
            className,
            label
        );

        node.type = 'button';

        node.addEventListener('click', callback);

        return node;

    }


    function showMessage(container, message, error = false) {

        const node = element(
            'div',
            error ? 'gl-empty gl-error' : 'gl-empty',
            message
        );

        container.replaceChildren(node);

    }


    async function fetchJSON(url, signal) {

        const response = await fetch(url, {
            method: 'GET',
            credentials: 'same-origin',
            cache: 'no-store',
            headers: {
                'Accept': 'application/json'
            },
            signal
        });

        if (!response.ok) {
            throw new Error(`Request failed: ${response.status}`);
        }

        return response.json();

    }


    // =====================================================
    // EMPLOYEE SEARCH AND SELECTION
    // =====================================================

    function initializeEmployeeSection(card, section) {

        const mode = section.dataset.mode;

        const search = section.querySelector(
            '[data-employee-search]'
        );

        const results = section.querySelector(
            '[data-employee-results]'
        );

        const pagination = section.querySelector(
            '[data-employee-pagination]'
        );

        const assignmentForm = section.querySelector(
            '[data-assignment-form]'
        );

        const selectedInput = section.querySelector(
            '[data-selected-customer]'
        );

        const selectedDisplay = section.querySelector(
            '[data-selected-display]'
        );

        const assignButton = section.querySelector(
            '[data-assign-button]'
        );

        const removalForm = card.querySelector(
            '[data-removal-form]'
        );

        let selectedEmployee = null;
        let controller = null;
        let timer = null;
        let loaded = false;
        let generation = 0;


        function updateSelection() {

            if (!assignmentForm) return;

            selectedInput.value = selectedEmployee
                ? selectedEmployee.id
                : '';

            assignButton.disabled = !selectedEmployee;

            selectedDisplay.textContent = selectedEmployee
                ? `Selected: ${selectedEmployee.name} (@${selectedEmployee.username})`
                : 'No employee selected';

            selectedDisplay.classList.toggle(
                'gl-has-selection',
                Boolean(selectedEmployee)
            );

            results.querySelectorAll('.gl-employee-row')
                .forEach(row => {

                    const selected = Boolean(
                        selectedEmployee &&
                        row.dataset.employeeId === selectedEmployee.id
                    );

                    row.classList.toggle(
                        'gl-selected',
                        selected
                    );

                    const action = row.querySelector(
                        '.gl-select-action'
                    );

                    if (action) {

                        action.textContent = selected
                            ? 'Selected'
                            : 'Select';

                        action.setAttribute(
                            'aria-pressed',
                            String(selected)
                        );

                    }

                });

        }


        function removeEmployee(employee) {

            if (!removalForm) return;

            const confirmed = window.confirm(
                `Remove ${employee.name}'s software seat?\n\n` +
                'This employee will lose access through this license. ' +
                'Your purchased subscription quantity will not change.'
            );

            if (!confirmed) return;

            const input = removalForm.querySelector(
                '[data-removal-customer]'
            );

            input.value = employee.id;

            removalForm.requestSubmit();

        }


        function createEmployeeRow(employee) {

            const row = element(
                'div',
                'gl-employee-row'
            );

            row.dataset.employeeId = employee.id;

            const avatar = element(
                'div',
                'gl-avatar',
                (employee.name || employee.username || '?')
                    .charAt(0)
                    .toUpperCase()
            );

            const info = element(
                'div',
                'gl-employee-info'
            );

            const name = element(
                'span',
                'gl-employee-name',
                employee.name || employee.username
            );

            let metadata = `@${employee.username}`;

            if (!employee.enabled) {
                metadata += ' · Disabled';
            } else if (!employee.verified) {
                metadata += ' · Unverified';
            }

            const username = element(
                'span',
                'gl-employee-meta',
                metadata
            );

            info.append(name, username);

            if (employee.email) {

                info.append(
                    element(
                        'span',
                        'gl-employee-email',
                        employee.email
                    )
                );

            }

            const role = element(
                'span',
                'gl-role',
                employee.role || 'member'
            );

            if (employee.role === 'owner') {
                role.classList.add('gl-role-owner');
            }

            if (employee.role === 'admin') {
                role.classList.add('gl-role-admin');
            }

            row.append(
                avatar,
                info,
                role
            );

            if (mode === 'assigned') {

                row.append(
                    button(
                        'Remove seat',
                        'gl-employee-action gl-remove-action',
                        () => removeEmployee(employee)
                    )
                );

            } else {

                const select = button(
                    'Select',
                    'gl-employee-action gl-select-action',
                    () => {

                        if (
                            selectedEmployee &&
                            selectedEmployee.id === employee.id
                        ) {

                            selectedEmployee = null;

                        } else {

                            selectedEmployee = employee;

                        }

                        updateSelection();

                    }
                );

                select.setAttribute(
                    'aria-pressed',
                    'false'
                );

                row.append(select);

            }

            return row;

        }


        function renderPagination(data) {

            pagination.replaceChildren();

            if (!data || !data.total) {

                pagination.hidden = true;

                return;

            }

            pagination.hidden = false;

            const description = element(
                'span',
                '',
                `Showing ${data.first}–${data.last} of ${data.total} employees`
            );

            const controls = element(
                'div',
                'gl-pagination-controls'
            );

            const previous = button(
                'Previous',
                '',
                () => loadEmployees(data.prev_num)
            );

            previous.disabled = !data.has_prev;

            const next = button(
                'Next',
                '',
                () => loadEmployees(data.next_num)
            );

            next.disabled = !data.has_next;

            controls.append(
                previous,
                element(
                    'span',
                    '',
                    `${data.page} / ${data.pages}`
                ),
                next
            );

            pagination.append(
                description,
                controls
            );

        }


        async function loadEmployees(page = 1) {

            if (controller) {
                controller.abort();
            }

            controller = new AbortController();

            const requestGeneration = ++generation;

            const url = new URL(
                card.dataset.employeeUrl,
                window.location.origin
            );

            url.searchParams.set(
                'q',
                search.value.trim()
            );

            url.searchParams.set('mode', mode);

            url.searchParams.set(
                'page',
                String(page)
            );

            showMessage(
                results,
                'Loading employees...'
            );

            pagination.hidden = true;

            try {

                const data = await fetchJSON(
                    url,
                    controller.signal
                );

                if (requestGeneration !== generation) {
                    return;
                }

                results.replaceChildren();

                if (!data.employees.length) {

                    let message;

                    if (search.value.trim()) {

                        message = 'No employees match your search.';

                    } else if (mode === 'assigned') {

                        message = 'No employees are assigned to this license.';

                    } else {

                        message = 'No eligible employees are available for assignment.';

                    }

                    showMessage(
                        results,
                        message
                    );

                } else {

                    const fragment = document.createDocumentFragment();

                    data.employees.forEach(employee => {

                        fragment.append(
                            createEmployeeRow(employee)
                        );

                    });

                    results.append(fragment);

                }

                renderPagination(data.pagination);

                updateSelection();

                loaded = true;

            } catch (error) {

                if (
                    error.name === 'AbortError' ||
                    requestGeneration !== generation
                ) {
                    return;
                }

                showMessage(
                    results,
                    'Unable to load employees. Please try again.',
                    true
                );

                loaded = false;

            }

        }


        // Load employees only when their section is opened.

        section.addEventListener('toggle', () => {

            if (section.open && !loaded) {

                loadEmployees(1);

            } else if (!section.open) {

                clearTimeout(timer);

                if (controller) {
                    controller.abort();
                }

                generation++;

            }

        });


        // Debounced live employee search.

        search.addEventListener('input', () => {

            clearTimeout(timer);

            if (controller) {
                controller.abort();
            }

            generation++;

            selectedEmployee = null;

            updateSelection();

            timer = setTimeout(() => {

                loadEmployees(1);

            }, SEARCH_DELAY);

        });


        // Confirm employee selection before assigning.

        if (assignmentForm) {

            assignmentForm.addEventListener('submit', event => {

                if (!selectedEmployee) {

                    event.preventDefault();

                    return;

                }

                assignButton.disabled = true;

                assignButton.textContent = 'Assigning seat...';

            });

        }


        if (section.open) {

            loadEmployees(1);

        }

    }


    root.querySelectorAll('.gl-license-card')
        .forEach(card => {

            card.querySelectorAll('[data-employee-section]')
                .forEach(section => {

                    initializeEmployeeSection(
                        card,
                        section
                    );

                });

        });


    // =====================================================
    // LICENSE SEARCH AUTOCOMPLETE
    // =====================================================

    const licenseSearch = document.getElementById(
        'gl-license-search'
    );

    const licenseSuggestions = document.getElementById(
        'gl-license-suggestions'
    );

    const licenseForm = document.getElementById(
        'gl-license-search-form'
    );

    if (
        licenseSearch &&
        licenseSuggestions &&
        licenseForm
    ) {

        let timer = null;
        let controller = null;
        let generation = 0;


        function hideSuggestions() {

            licenseSuggestions.hidden = true;

            licenseSuggestions.replaceChildren();

        }


        function cancelSuggestions() {

            clearTimeout(timer);

            if (controller) {
                controller.abort();
            }

            generation++;

            hideSuggestions();

        }


        async function loadSuggestions() {

            const value = licenseSearch.value.trim();

            if (value.length < 2) {

                hideSuggestions();

                return;

            }

            if (controller) {
                controller.abort();
            }

            controller = new AbortController();

            const requestGeneration = ++generation;

            const url = new URL(
                root.dataset.licenseSuggestions,
                window.location.origin
            );

            url.searchParams.set('q', value);

            try {

                const data = await fetchJSON(
                    url,
                    controller.signal
                );

                if (requestGeneration !== generation) {
                    return;
                }

                licenseSuggestions.replaceChildren();

                if (!data.suggestions.length) {

                    hideSuggestions();

                    return;

                }

                data.suggestions.forEach(suggestion => {

                    const option = button(
                        '',
                        'gl-license-suggestion',
                        () => {

                            licenseSearch.value = suggestion.value;

                            const status = licenseForm.querySelector(
                                '[name="status"]'
                            );

                            if (status) {
                                status.value = 'all';
                            }

                            cancelSuggestions();

                            licenseForm.requestSubmit();

                        }
                    );

                    option.append(
                        element(
                            'strong',
                            '',
                            suggestion.label
                        ),
                        element(
                            'small',
                            '',
                            suggestion.detail
                        )
                    );

                    licenseSuggestions.append(option);

                });

                licenseSuggestions.hidden = false;

            } catch (error) {

                if (
                    error.name !== 'AbortError' &&
                    requestGeneration === generation
                ) {

                    hideSuggestions();

                }

            }

        }


        licenseSearch.addEventListener('input', () => {

            cancelSuggestions();

            timer = setTimeout(
                loadSuggestions,
                SEARCH_DELAY
            );

        });


        licenseSearch.addEventListener('keydown', event => {

            if (event.key === 'Escape') {

                cancelSuggestions();

            }

            if (
                event.key === 'ArrowDown' &&
                !licenseSuggestions.hidden
            ) {

                const first = licenseSuggestions.querySelector(
                    'button'
                );

                if (first) {

                    event.preventDefault();

                    first.focus();

                }

            }

        });


        document.addEventListener('click', event => {

            if (
                !licenseSuggestions.contains(event.target) &&
                event.target !== licenseSearch
            ) {

                cancelSuggestions();

            }

        });

    }

});
