from .browser_pairing import Pairing
from .plugin_catalog import catalog
from .transport import connect


def apply(db, context, fields):
    connect(fields["email"], fields["password"], fields["mode"])


session = Pairing(catalog, apply)


def begin_plugin_connection() -> dict:
    """Open a private browser session to connect a Mail.ru mailbox."""
    return session.begin()
