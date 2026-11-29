
import logging
import os
import signal
import threading
import time

from sqlalchemy import text

from main import app
from management import db

from billing import reconciliation_interval

from seat_reconciliation import (
    reconcile_pending_seat_changes
)


# =========================================================
# WORKER CONFIGURATION
# =========================================================

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s'
)

logger = logging.getLogger('guardian.billing.worker')

WORKER_LOCK_ID = 714209831

stop_event = threading.Event()


def worker_enabled():

    return os.getenv(
        'GUARDIAN_BILLING_WORKER_ENABLED',
        'false'
    ).strip().lower() in (
        'true',
        '1',
        'yes'
    )


# =========================================================
# GRACEFUL SHUTDOWN
# =========================================================

def request_shutdown(signum, frame):

    stop_event.set()


signal.signal(
    signal.SIGTERM,
    request_shutdown
)

signal.signal(
    signal.SIGINT,
    request_shutdown
)


# =========================================================
# RECONCILIATION TASKS
# =========================================================

def run_seat_reconciliation():

    try:

        results = reconcile_pending_seat_changes()

        logger.info(
            'Seat reconciliation: %s',
            results
        )

        return results

    except Exception:

        db.session.rollback()

        logger.exception(
            'Seat reconciliation failed.'
        )

        return None

    finally:

        db.session.remove()


# =========================================================
# RECONCILIATION CYCLE
# =========================================================

def run_reconciliation_cycle():

    started = time.monotonic()

    with app.app_context():

        # Keep the advisory lock on a dedicated
        # database connection for the entire cycle.

        with db.engine.connect() as connection:

            acquired = connection.execute(
                text(
                    'SELECT pg_try_advisory_lock(:lock_id)'
                ),
                {
                    'lock_id': WORKER_LOCK_ID
                }
            ).scalar()

            connection.commit()

            if not acquired:

                logger.info(
                    'Another billing worker is running. '
                    'Skipping reconciliation cycle.'
                )

                return

            try:

                logger.info(
                    'Starting billing reconciliation.'
                )

                run_seat_reconciliation()

            finally:

                db.session.remove()

                try:

                    connection.execute(
                        text(
                            'SELECT pg_advisory_unlock(:lock_id)'
                        ),
                        {
                            'lock_id': WORKER_LOCK_ID
                        }
                    )

                    connection.commit()

                except Exception:

                    connection.invalidate()

                    logger.exception(
                        'Unable to release billing worker lock.'
                    )

    logger.info(
        'Billing reconciliation finished in %.2f seconds.',
        time.monotonic() - started
    )


# =========================================================
# WORKER MAIN LOOP
# =========================================================

def main():

    if not worker_enabled():

        logger.warning(
            'Guardian billing worker is disabled.'
        )

        return

    interval = reconciliation_interval()

    logger.info(
        'Guardian billing worker started.'
    )

    logger.info(
        'Reconciliation interval: %s seconds.',
        interval
    )

    while not stop_event.is_set():

        started = time.monotonic()

        try:

            run_reconciliation_cycle()

        except Exception:

            logger.exception(
                'Billing reconciliation cycle failed.'
            )

        elapsed = time.monotonic() - started

        delay = max(
            1,
            interval - elapsed
        )

        logger.info(
            'Next reconciliation in %.0f seconds.',
            delay
        )

        stop_event.wait(delay)

    logger.info(
        'Guardian billing worker stopped.'
    )


if __name__ == '__main__':

    main()
