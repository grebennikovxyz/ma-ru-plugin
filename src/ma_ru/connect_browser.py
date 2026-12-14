from .accounts import Problem
from .browser_pairing import LOCAL_SETUP, Pairing
from .plugin_catalog import catalog
from .transport import connect


def apply(db, context, fields):
    connect(fields["email"], fields["password"], fields["mode"])


session = Pairing(catalog, apply)


def begin_plugin_connection() -> dict:
    """Open a private browser session to connect a Mail.ru mailbox."""
    try:
        return session.begin()
    except Problem as exc:
        return {"status": "connection_failed", "next": f"{exc} {LOCAL_SETUP}"}
    except Exception:  # noqa: BLE001 - never expose errors from the local key store in chat
        return {
            "status": "connection_failed",
            "next": f"Проверьте доступ к хранилищу. {LOCAL_SETUP}",
        }
