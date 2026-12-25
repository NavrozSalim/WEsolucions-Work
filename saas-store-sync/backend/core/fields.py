"""
Encrypted storage for sensitive values (e.g. store API tokens).
Production requires ENCRYPTION_KEY; debug can auto-generate an in-memory key.
"""
import logging
from django.conf import settings
from django.db import models

logger = logging.getLogger(__name__)

_DEV_FERNET = None


def _get_fernet():
    from cryptography.fernet import Fernet

    global _DEV_FERNET
    key = getattr(settings, 'ENCRYPTION_KEY', None) or ''
    if isinstance(key, str):
        key = key.strip()
    if key:
        key_b = key.encode() if isinstance(key, str) else key
        try:
            return Fernet(key_b)
        except Exception as exc:
            raise RuntimeError("Invalid ENCRYPTION_KEY: expected valid Fernet key") from exc

    if getattr(settings, 'DEBUG', False):
        if _DEV_FERNET is None:
            _DEV_FERNET = Fernet(Fernet.generate_key())
            logger.warning("ENCRYPTION_KEY is missing in DEBUG mode; using ephemeral in-memory key")
        return _DEV_FERNET

    raise RuntimeError("ENCRYPTION_KEY is required when DEBUG=False")


class UnreadableSecret(str):
    """A saved secret this server cannot decrypt. It reads as empty, and saving it writes ``stored`` back unchanged:
    a server with a wrong ENCRYPTION_KEY must not wipe the keys the other servers can still read."""

    def __new__(cls, stored=''):
        self = super().__new__(cls, '')
        self.stored = stored
        return self


class EncryptedTextField(models.TextField):
    """
    Store encrypted text in DB. Encrypt on write, decrypt on read.
    Set ENCRYPTION_KEY in env (Fernet.generate_key().decode()).
    """

    def get_prep_value(self, value):
        if isinstance(value, UnreadableSecret):
            return value.stored
        value = super().get_prep_value(value)
        if value in (None, ''):
            return value
        return _get_fernet().encrypt(str(value).encode()).decode()

    def from_db_value(self, value, expression, connection):
        if value in (None, ''):
            return value
        try:
            return _get_fernet().decrypt(value.encode()).decode()
        except Exception as exc:
            # Wrong ENCRYPTION_KEY, rotated key, legacy plaintext, or corrupted blob.
            logger.warning(
                "EncryptedTextField decrypt failed (%s); it reads as empty here and the saved value is kept. "
                "Check ENCRYPTION_KEY on this server first; re-enter the secret in Store Settings if the key is right.",
                exc.__class__.__name__,
            )
            return UnreadableSecret(value)

    def to_python(self, value):
        if value in (None, ''):
            return value
        if isinstance(value, str) and value.startswith('gAAAA'):
            try:
                return _get_fernet().decrypt(value.encode()).decode()
            except Exception:
                return value
        return value

    def get_db_prep_value(self, value, connection, prepared=False):
        value = super().get_db_prep_value(value, connection, prepared)
        return value
