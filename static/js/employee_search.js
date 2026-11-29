'use strict';

document.addEventListener('DOMContentLoaded', () => {
    const input = document.getElementById('employee-search');
    const dropdown = document.getElementById('employee-suggestions');
    const wrapper = document.getElementById('employee-search-wrapper');
    const announcement = document.getElementById('employee-search-announcement');

    const form = input?.closest('form');
    const endpoint = input?.dataset.suggestionsUrl;

    if (!input || !dropdown || !wrapper || !form || !endpoint) return;

    const role = form.querySelector('[name="role"]');
    const status = form.querySelector('[name="status"]');

    let timer;
    let controller;
    let generation = 0;

    function close() {
        clearTimeout(timer);
        controller?.abort();

        generation++;

        dropdown.hidden = true;
        dropdown.replaceChildren();

        input.setAttribute('aria-expanded', 'false');
    }

    function show() {
        dropdown.hidden = false;
        input.setAttribute('aria-expanded', 'true');
    }

    function element(tag, cls, value) {
        const node = document.createElement(tag);

        node.className = cls;

        if (value !== undefined) {
            node.textContent = value;
        }

        return node;
    }

    function message(value) {
        dropdown.replaceChildren(
            element('div', 'company-suggestion-message', value)
        );

        show();

        if (announcement) {
            announcement.textContent = value;
        }
    }

    function render(results) {
        if (!results.length) {
            return message('No matching employees found.');
        }

        dropdown.replaceChildren(
            element(
                'div',
                'company-suggestion-heading',
                'Matching employees'
            )
        );

        for (const employee of results) {
            const button = element(
                'button',
                'company-suggestion-item'
            );

            button.type = 'button';

            const avatar = element(
                'span',
                'company-suggestion-avatar',
                (employee.name || employee.username || '?')
                    .charAt(0)
                    .toUpperCase()
            );

            const identity = element(
                'span',
                'company-suggestion-identity'
            );

            identity.append(
                element(
                    'strong',
                    'company-suggestion-name',
                    employee.name
                ),
                element(
                    'span',
                    'company-suggestion-username',
                    '@' + employee.username
                ),
                element(
                    'span',
                    'company-suggestion-email',
                    employee.email
                )
            );

            const meta = element(
                'span',
                'company-suggestion-meta'
            );

            meta.append(
                element(
                    'span',
                    'company-suggestion-role',
                    employee.role
                ),
                element(
                    'span',
                    'company-suggestion-status',
                    employee.status
                )
            );

            button.append(avatar, identity, meta);

            button.addEventListener('click', () => {
                input.value = employee.email;

                close();

                form.requestSubmit();
            });

            dropdown.append(button);
        }

        show();

        if (announcement) {
            announcement.textContent =
                `${results.length} matching employees.`;
        }
    }

    function schedule() {
        close();

        const q = input.value.trim();

        // Require at least two characters before searching.
        if (q.length < 2) return;

        const current = generation;

        // Wait until the user stops typing.
        timer = setTimeout(async () => {
            controller = new AbortController();

            message('Searching employees…');

            try {
                const url = new URL(
                    endpoint,
                    window.location.origin
                );

                url.searchParams.set('q', q);

                url.searchParams.set(
                    'role',
                    role?.value || 'all'
                );

                url.searchParams.set(
                    'status',
                    status?.value || 'all'
                );

                const response = await fetch(url, {
                    credentials: 'same-origin',
                    cache: 'no-store',

                    headers: {
                        'Accept': 'application/json'
                    },

                    signal: controller.signal
                });

                if (!response.ok) {
                    throw new Error('Search failed');
                }

                const results = await response.json();

                if (!Array.isArray(results)) {
                    throw new Error('Invalid response');
                }

                // Ignore outdated search responses.
                if (current === generation) {
                    render(results);
                }

            } catch (error) {
                if (
                    error.name !== 'AbortError' &&
                    current === generation
                ) {
                    message(
                        'Suggestions unavailable. Use the Search button.'
                    );
                }
            }

        }, 300);
    }

    // Search when typing or focusing the search field.
    input.addEventListener('input', schedule);
    input.addEventListener('focus', schedule);

    // Close suggestions when filters change.
    role?.addEventListener('change', close);
    status?.addEventListener('change', close);

    form.addEventListener('submit', close);

    // Close suggestions when clicking outside.
    document.addEventListener('click', event => {
        if (!wrapper.contains(event.target)) {
            close();
        }
    });

    // Close suggestions when leaving the search area.
    wrapper.addEventListener('focusout', event => {
        if (!wrapper.contains(event.relatedTarget)) {
            close();
        }
    });

    // Keyboard navigation.
    wrapper.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            event.preventDefault();

            input.focus();
            close();

            return;
        }

        if (
            dropdown.hidden ||
            !['ArrowDown', 'ArrowUp'].includes(event.key)
        ) {
            return;
        }

        const buttons = Array.from(
            dropdown.querySelectorAll('button')
        );

        if (!buttons.length) return;

        event.preventDefault();

        const index = buttons.indexOf(
            document.activeElement
        );

        const next = event.key === 'ArrowDown'
            ? (index + 1) % buttons.length
            : (
                index < 0
                    ? buttons.length - 1
                    : (index - 1 + buttons.length) % buttons.length
            );

        buttons[next].focus();
    });
});