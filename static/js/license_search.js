'use strict';

document.addEventListener('DOMContentLoaded', () => {

    const form = document.getElementById(
        'license-search-form'
    );

    const search = document.getElementById(
        'existing-license-search'
    );

    const status = document.getElementById(
        'existing-license-status'
    );

    const product = document.getElementById(
        'existing-license-product'
    );

    const kind = document.getElementById(
        'existing-license-kind'
    );

    const clear = document.getElementById(
        'clear-license-filters'
    );

    const results = document.getElementById(
        'license-search-results'
    );

    const count = document.getElementById(
        'license-results-count'
    );

    const message = document.getElementById(
        'license-search-status'
    );

    if (
        !form ||
        !search ||
        !status ||
        !product ||
        !kind ||
        !clear ||
        !results ||
        !count ||
        !message
    ) {
        return;
    }

    const endpoint = form.dataset.searchUrl;

    if (!endpoint) {
        return;
    }

    let timer = null;
    let controller = null;
    let generation = 0;


    // Cancel outdated requests.

    function cancelPending() {

        clearTimeout(timer);

        controller?.abort();

        generation++;

        results.classList.remove(
            'guardian-license-results-loading'
        );

        results.setAttribute(
            'aria-busy',
            'false'
        );
    }


    // Build search parameters.

    function parameters(page) {

        const params = new URLSearchParams();

        const query = search.value.trim();

        if (query) {
            params.set('q', query);
        }

        if (status.value) {
            params.set('status', status.value);
        }

        if (product.value) {
            params.set('product', product.value);
        }

        if (kind.value) {
            params.set('kind', kind.value);
        }

        if (page > 1) {
            params.set('page', String(page));
        }

        return params;
    }


    // Retrieve a page of license results.

    async function loadResults(page = 1, scroll = false) {

        cancelPending();

        const current = generation;

        controller = new AbortController();

        const params = parameters(page);

        const url = new URL(
            endpoint,
            window.location.origin
        );

        url.search = params.toString();

        results.classList.add(
            'guardian-license-results-loading'
        );

        results.setAttribute(
            'aria-busy',
            'true'
        );

        message.textContent = 'Searching licenses…';

        try {

            const response = await fetch(url, {

                method: 'GET',

                credentials: 'same-origin',

                cache: 'no-store',

                headers: {
                    'Accept': 'application/json'
                },

                signal: controller.signal

            });

            if (!response.ok) {

                throw new Error(
                    `Search failed: ${response.status}`
                );
            }

            const data = await response.json();

            if (
                typeof data.html !== 'string' ||
                !Number.isInteger(data.total) ||
                !Number.isInteger(data.page)
            ) {

                throw new Error(
                    'Invalid search response'
                );
            }

            if (current !== generation) {
                return;
            }

            // HTML is rendered by our authenticated
            // Flask endpoint using Jinja autoescaping.

            results.innerHTML = data.html;

            count.textContent =
                `${data.total.toLocaleString()} records`;

            message.textContent =
                `${data.per_page} licenses per page`;

            // Preserve search parameters in the URL.

            const updatedParams = parameters(data.page);

            const currentUrl = new URL(
                window.location.href
            );

            currentUrl.search =
                updatedParams.toString();

            window.history.replaceState(
                null,
                '',
                currentUrl
            );

            if (scroll) {

                document.getElementById(
                    'existing-licenses'
                )?.scrollIntoView({

                    behavior: window.matchMedia(
                        '(prefers-reduced-motion: reduce)'
                    ).matches ? 'auto' : 'smooth',

                    block: 'start'

                });
            }

        } catch (error) {

            if (
                error.name !== 'AbortError' &&
                current === generation
            ) {

                message.textContent =
                    'Unable to refresh licenses. Previous results remain displayed.';

                console.error(
                    'License search failed:',
                    error
                );
            }

        } finally {

            if (current === generation) {

                results.classList.remove(
                    'guardian-license-results-loading'
                );

                results.setAttribute(
                    'aria-busy',
                    'false'
                );
            }
        }
    }


    // Debounced live search.

    search.addEventListener('input', () => {

        cancelPending();

        message.textContent = 'Waiting for search…';

        timer = setTimeout(() => {

            loadResults(1);

        }, 300);
    });


    // Filters apply immediately.

    [status, product, kind].forEach(control => {

        control.addEventListener('change', () => {

            loadResults(1);

        });
    });


    // Enter key performs an immediate search.

    form.addEventListener('submit', event => {

        event.preventDefault();

        loadResults(1);
    });


    // Reset all filters.

    clear.addEventListener('click', () => {

        search.value = '';
        status.value = '';
        product.value = '';
        kind.value = '';

        loadResults(1);
    });


    // Pagination uses event delegation because the
    // results container is replaced after each request.

    results.addEventListener('click', event => {

        const button = event.target.closest(
            'button[data-page]'
        );

        if (
            !button ||
            button.disabled ||
            !results.contains(button)
        ) {
            return;
        }

        const page = Number(
            button.dataset.page
        );

        if (
            !Number.isInteger(page) ||
            page < 1
        ) {
            return;
        }

        loadResults(page, true);
    });

});