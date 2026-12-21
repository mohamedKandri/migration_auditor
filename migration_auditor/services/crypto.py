"""Symmetric encryption of source credentials (Fernet, AES-128 + HMAC)."""
import logging

from odoo import tools

_logger = logging.getLogger(__name__)

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover - declared in external_dependencies
    Fernet = InvalidToken = None

KEY_PARAM = "migration_auditor.secret_key"
CONFIG_KEY = "migration_auditor_key"


def _get_key(env):
    """Return the encryption key.

    The key from the server configuration file wins, so that a database dump
    alone cannot decrypt the stored secrets. Without it, a key is generated
    once and kept in a system parameter (readable by administrators only).
    """
    key = tools.config.get(CONFIG_KEY)
    if key:
        return key.encode()
    params = env["ir.config_parameter"].sudo()
    key = params.get_param(KEY_PARAM)
    if not key:
        key = Fernet.generate_key().decode()
        params.set_param(KEY_PARAM, key)
        _logger.info("Migration Auditor: generated a new credential encryption key")
    return key.encode()


def encrypt(env, plain):
    if not plain:
        return False
    return Fernet(_get_key(env)).encrypt(plain.encode()).decode()


def decrypt(env, token):
    if not token:
        return ""
    try:
        return Fernet(_get_key(env)).decrypt(token.encode()).decode()
    except InvalidToken:
        _logger.warning("Migration Auditor: a stored secret cannot be decrypted "
                        "(was the encryption key changed?)")
        return ""
