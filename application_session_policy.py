"""Product session limits. Token issuance must hold the customer row lock."""

def session_limit(data):
    value=(data or {}).get('max_active_sessions',1)
    # Missing or invalid configuration fails closed.
    return value if type(value) is int and 1 <= value <= 100 else 1


def partition_sessions(sessions, fingerprint, device_for):
    """Return expired, same-device and other active sessions, without mutations."""
    expired=[]; same=[]; other=[]
    for session in sessions:
        if not session.active:
            expired.append(session)
        else:
            device=device_for(session.device_id)
            if device is not None and device.fingerprint == fingerprint:
                same.append(session)
            else:
                other.append(session)
    return expired,same,other


def migrate_session_index(engine):
    from sqlalchemy import text
    with engine.begin() as connection:
        if connection.dialect.name == 'postgresql':
            connection.execute(text('LOCK TABLE guardian_application_session IN SHARE ROW EXCLUSIVE MODE'))
        connection.execute(text(
            'CREATE UNIQUE INDEX IF NOT EXISTS uq_guardian_active_device_product_session '
            'ON guardian_application_session (customer_id, product, device_id) '
            'WHERE revoked = false'
        ))
        connection.execute(text('DROP INDEX IF EXISTS uq_guardian_active_application_session'))
