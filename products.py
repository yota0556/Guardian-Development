# Default Guardian Development product catalog.
# Status and links should reflect actual product availability.

PRODUCTS = {
    'mormods': {
        'name': 'MorMods',
        'category': 'Digital distribution',
        'status': 'In development',
        'mark': 'M',
        'accent': 'violet',
        'access': 'licensed',

        'tagline': 'Sharing mods shouldn’t be a second job.',

        'description': (
            'A distribution platform designed to simplify how '
            'independent mod creators manage their communities, '
            'control software access and distribute their work.'
        ),

        'features': [
            (
                'Access management',
                'Discord-connected access controls designed '
                'for creator communities.'
            ),
            (
                'Serialized downloads',
                'Individualized downloads designed to help '
                'creators trace distribution.'
            ),
            (
                'Creator tools',
                'Centralized management of modifications, '
                'releases and downloads.'
            ),
            (
                'Branded storefronts',
                'Dedicated distribution websites built '
                'around individual creator communities.'
            ),
        ],

        'url': None,
    },

    'tsp': {
        'name': 'Texture Surface Painter',
        'category': 'Desktop software',
        'status': 'Available',
        'mark': 'TSP',
        'accent': 'indigo',
        'access': 'licensed',

        'tagline': 'Less repetitive work. More time creating.',

        'description': (
            'A dedicated 3D texture painting application '
            'designed to simplify the creation of custom '
            'dirt and wear textures for Farming Simulator '
            'modifications.'
        ),

        'features': [
            (
                'Interactive 3D painting',
                'Paint dirt and wear directly onto your '
                '3D models using customizable brushes.'
            ),
            (
                'Independent texture channels',
                'Control dirt and wear independently '
                'for detailed and realistic results.'
            ),
            (
                'Real-time previews',
                'Inspect texture masks and material '
                'appearance throughout the painting process.'
            ),
            (
                'Mesh and material controls',
                'Control which components and surfaces '
                'receive paint.'
            ),
            (
                'Blender integration',
                'Import models directly from compatible '
                'Blender project files.'
            ),
            (
                'Project management',
                'Save and resume painting work using '
                'dedicated .yota project files.'
            ),
            (
                'Texture exports',
                'Export DDS and PNG texture maps for '
                'use in GIANTS Editor.'
            ),
            (
                'Guardian integration',
                'Centralized account authentication, '
                'software licensing and verified updates.'
            ),
        ],

        'url': None,
    },

    'texture-workshop': {
        'name': 'Texture Workshop',
        'category': 'Desktop software',
        'status': 'Available',
        'mark': 'TW',
        'accent': 'violet',
        'access': 'free',

        'tagline': 'Less time converting. More time creating.',

        'description': (
            'A free, lightweight batch image and texture '
            'conversion application built for mod creators, '
            'game developers and 3D artists.'
        ),

        'features': [
            (
                'Batch conversion',
                'Convert entire directories of images '
                'in a single operation.'
            ),
            (
                'Automatic format detection',
                'Automatically identify supported images '
                'within selected directories.'
            ),
            (
                'DDS compression',
                'Generate game-ready DDS textures using '
                'supported compression and mipmap options.'
            ),
            (
                'Multiple output formats',
                'Convert between DDS, PNG, JPEG, WEBP, '
                'BMP, TGA and TIFF.'
            ),
            (
                'Quality controls',
                'Configure supported image quality '
                'and compression settings.'
            ),
            (
                'Safe file handling',
                'Preserve original images by default '
                'with optional validated source deletion.'
            ),
            (
                'Guardian integration',
                'Free Guardian account authentication '
                'and verified software updates.'
            ),
        ],

        'url': None,
    },
}