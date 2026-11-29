import os
import json
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import URLError

from flask import request, current_app


VERIFY_URL = (
    'https://challenges.cloudflare.com/turnstile/v0/siteverify'
)

ALLOWED_HOSTNAMES = {
    'guardiandevelopment.net',
    'www.guardiandevelopment.net'
}


def verify_turnstile(expected_action):

    secret = os.getenv(
        'TURNSTILE_SECRET_KEY', ''
    ).strip()

    token = request.form.get(
        'cf-turnstile-response', ''
    ).strip()

    if not secret:
        current_app.logger.error(
            'Turnstile secret key is not configured'
        )
        return False

    if not token or len(token) > 2048:
        return False

    payload = urlencode({
        'secret': secret,
        'response': token
    }).encode('utf-8')

    verification_request = Request(
        VERIFY_URL,
        data=payload,
        headers={
            'Content-Type':
                'application/x-www-form-urlencoded'
        },
        method='POST'
    )

    try:

        with urlopen(
            verification_request,
            timeout=8
        ) as response:

            result = json.load(response)

    except (URLError, TimeoutError, ValueError):

        current_app.logger.warning(
            'Turnstile verification unavailable'
        )

        return False

    if result.get('success') is not True:
        return False

    if result.get('hostname') not in ALLOWED_HOSTNAMES:
        return False

    if result.get('action') != expected_action:
        return False

    return True