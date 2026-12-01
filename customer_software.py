
"""Customer software library and authorized downloads."""

from flask import (
    g,
    request,
    render_template,
    redirect,
    url_for,
    abort,
    jsonify
)

from management import (
    db,
    Product,
    Release,
    limiter,
    version,
    public_download_url
)

from accounts import accounts, account_available

from licensing import (
    entitlements,
    licensed
)


SOFTWARE_PAGE_SIZE = 10


LICENSE_LABELS = {

    'subscription': 'Subscription',

    'lifetime': 'Lifetime',

    'complimentary': 'Complimentary',

    'trial': 'Trial',

    'tester': 'Tester',

    'developer': 'Developer'

}


# =========================================================
# CUSTOMER AUTHORIZATION
# =========================================================

def require_software_customer():

    user = g.customer

    if not user:

        abort(401)

    if not account_available(user):

        abort(403)

    return user


# =========================================================
# PRODUCT INFORMATION
# =========================================================

def software_name(product):

    return (

        product.data.get('name')

        or product.data.get('title')

        or product.slug

    )


def software_description(product):

    return (

        product.data.get('description')

        or product.data.get('summary')

        or product.data.get('tagline')

        or ''

    )


# =========================================================
# CUSTOMER SOFTWARE LIBRARY
# =========================================================

def customer_software_library(user):

    grants = entitlements(user)

    if not grants:

        return []

    # Group licenses by product.

    product_grants = {}

    global_grants = []

    for license in grants:

        if license.product is None:

            global_grants.append(license)

        else:

            product_grants.setdefault(
                license.product,
                []
            ).append(license)

    # Developer licenses can grant access to all products.

    query = Product.query

    if not global_grants:

        query = query.filter(
            Product.slug.in_(product_grants.keys())
        )

    products = query.all()

    software = []

    for product in products:

        licenses = (

            product_grants.get(
                product.slug,
                []
            )

            + global_grants

        )

        if not licenses:

            continue

        license_types = sorted({

            LICENSE_LABELS.get(
                license.kind,
                license.kind.title()
            )

            for license in licenses

        })

        # Determine the effective expiration date.
        # A non-expiring license takes precedence.

        permanent = any(

            license.expires is None

            for license in licenses

        )

        expires = None

        if not permanent:

            expires = max(

                license.expires

                for license in licenses

                if license.expires is not None

            )

        has_subscription = any(

            license.source == 'stripe'

            and license.kind == 'subscription'

            for license in licenses

        )

        software.append({

            'product': product,

            'slug': product.slug,
            'icon': product.data.get('icon'),

            'name': software_name(product),

            'description': software_description(product),

            'licenses': licenses,

            'license_types': license_types,

            'license_count': len(licenses),

            'permanent': permanent,

            'expires': expires,

            'has_subscription': has_subscription,

            'latest_release': None

        })

    return sorted(

        software,

        key=lambda row: row['name'].casefold()

    )


# =========================================================
# SEARCH AND FILTERING
# =========================================================

def filter_software(software, search='', kind='all'):

    search = search.casefold()

    results = []

    for row in software:

        if kind != 'all':

            if not any(

                license.kind == kind

                for license in row['licenses']

            ):

                continue

        if search:

            searchable = ' '.join([

                row['name'],

                row['slug'],

                *row['license_types']

            ]).casefold()

            if search not in searchable:

                continue

        results.append(row)

    return results


# =========================================================
# PAGINATION
# =========================================================

def software_pagination(total, requested_page):

    pages = max(

        1,

        (total + SOFTWARE_PAGE_SIZE - 1)

        // SOFTWARE_PAGE_SIZE

    )

    page = min(

        max(requested_page, 1),

        pages

    )

    offset = (

        page - 1

    ) * SOFTWARE_PAGE_SIZE

    return {

        'page': page,

        'pages': pages,

        'total': total,

        'offset': offset,

        'first': offset + 1 if total else 0,

        'last': min(

            offset + SOFTWARE_PAGE_SIZE,

            total

        ),

        'has_prev': page > 1,

        'has_next': page < pages,

        'prev_num': page - 1,

        'next_num': page + 1

    }


# =========================================================
# RELEASE INFORMATION
# =========================================================

def published_software_releases(slugs):

    if not slugs:

        return {}

    releases = Release.query.filter(

        Release.product.in_(slugs),

        Release.status == 'published',

        Release.channel == 'stable'

    ).all()

    grouped = {}

    for release in releases:

        grouped.setdefault(

            release.product,

            []

        ).append(release)

    for slug in grouped:

        grouped[slug].sort(

            key=lambda release: version(
                release.version
            ),

            reverse=True

        )

    return grouped


# =========================================================
# MY SOFTWARE PAGE
# =========================================================

@accounts.get('/software')
@limiter.limit('60 per minute')
def software_library():

    if not g.customer:

        return redirect(

            url_for('accounts.signin')

        )

    user = require_software_customer()

    search = request.args.get(

        'q', ''

    ).strip()[:150]

    kind = request.args.get(

        'kind', 'all'

    )

    if kind not in ('all', *LICENSE_LABELS):

        kind = 'all'

    requested_page = request.args.get(

        'page', 1, type=int

    )

    all_software = customer_software_library(user)

    # Statistics are calculated before applying filters.

    stats = {

        'products': len(all_software),

        'subscriptions': sum(

            1

            for row in all_software

            if row['has_subscription']

        ),

        'non_expiring': sum(

            1

            for row in all_software

            if row['permanent']

        )

    }

    software = filter_software(

        all_software,

        search=search,

        kind=kind

    )

    pagination = software_pagination(

        len(software),

        requested_page

    )

    software = software[

        pagination['offset']:

        pagination['offset'] + SOFTWARE_PAGE_SIZE

    ]

    # Load release information only for displayed products.

    releases = published_software_releases([

        row['slug']

        for row in software

    ])

    for row in software:

        available_releases = releases.get(

            row['slug'],

            []

        )

        if available_releases:

            row['latest_release'] = available_releases[0]

        row['release_count'] = len(
            available_releases
        )

    return render_template(

        'customer_software.html',

        software=software,

        stats=stats,

        search=search,

        kind=kind,

        pagination=pagination,

        license_labels=LICENSE_LABELS

    )


# =========================================================
# SOFTWARE SEARCH AUTOCOMPLETE
# =========================================================

@accounts.get('/software/suggestions')
@limiter.limit('120 per minute')
def software_suggestions():

    user = require_software_customer()

    search = request.args.get(

        'q', ''

    ).strip()[:150]

    kind = request.args.get(

        'kind', 'all'

    )

    if kind not in ('all', *LICENSE_LABELS):

        kind = 'all'

    if len(search) < 2:

        return jsonify({

            'suggestions': []

        })

    software = customer_software_library(user)

    software = filter_software(

        software,

        search=search,

        kind=kind

    )

    suggestions = []

    for row in software[:8]:

        suggestions.append({

            'value': row['name'],

            'label': row['name'],

            'detail': ', '.join(
                row['license_types']
            )

        })

    response = jsonify({

        'suggestions': suggestions

    })

    response.headers['Cache-Control'] = 'no-store'

    return response


# =========================================================
# INDIVIDUAL SOFTWARE DETAILS
# =========================================================

@accounts.get('/software/<slug>')
@limiter.limit('60 per minute')
def software_detail(slug):

    if not g.customer:

        return redirect(

            url_for('accounts.signin')

        )

    user = require_software_customer()

    if not licensed(user, slug):

        abort(403)

    software = customer_software_library(user)

    selected = next(

        (

            row

            for row in software

            if row['slug'] == slug

        ),

        None

    )

    if selected is None:

        abort(404)

    releases = published_software_releases([slug]).get(

        slug,

        []

    )

    selected['latest_release'] = (

        releases[0]

        if releases

        else None

    )

    return render_template(

        'customer_software_detail.html',

        software=selected,

        releases=releases,

        license_labels=LICENSE_LABELS

    )


# =========================================================
# AUTHORIZED SOFTWARE DOWNLOADS
# =========================================================

@accounts.post('/software/<slug>/download/<int:release_id>')
@limiter.limit('10 per minute')
def software_download(slug, release_id):

    user = require_software_customer()

    # Never trust the product or release ID supplied
    # by the browser without checking the license.

    if not licensed(user, slug):

        abort(403)

    release = Release.query.filter_by(

        id=release_id,

        product=slug,

        status='published',

        channel='stable'

    ).first()

    if not release:

        abort(404)

    # Generate the existing short-lived Cloudflare R2 URL.

    download_url = public_download_url(release)

    # Increment the download counter atomically.

    Release.query.filter_by(

        id=release.id

    ).update({

        Release.downloads: Release.downloads + 1

    })

    db.session.commit()

    response = redirect(

        download_url,

        code=303

    )

    response.headers['Cache-Control'] = 'no-store'

    return response
