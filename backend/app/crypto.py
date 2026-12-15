"""Key derivation and small crypto helpers shared by the account and moderation features.

One `SECRET_KEY` has to serve several unrelated purposes (encrypting TOTP secrets, signing
the 2FA-pending cookie, hashing report IPs). Using the raw key for all of them would mean a
leak or misuse in one place (say, a signature oracle) hands out the others. HKDF derives a
separate 32-byte subkey per purpose, so each use is cryptographically isolated.

Purposes in use (the string is part of the key, so renaming one invalidates what it made):
- `totp-v1`        Fernet key for TOTP secrets at rest
- `mfa-cookie-v1`  HS256 key for the short-lived `shrt_mfa` cookie
- `report-ip-v1`   HMAC key for the per-day abuse-report dedupe hash

Rotating SECRET_KEY changes every derived key: sessions and `shrt_mfa` cookies stop
verifying, stored TOTP secrets cannot be decrypted (`decrypt_secret` returns None and the
caller must fail closed), and report `ip_hash` values stop matching earlier ones (dedupe
restarts). Recovery codes are hashed without this key, so they keep working.
"""

import base64
import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

TOTP_PURPOSE = "totp-v1"
MFA_COOKIE_PURPOSE = "mfa-cookie-v1"
REPORT_IP_PURPOSE = "report-ip-v1"


def sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def derive_key(secret_key: str, purpose: str) -> bytes:
    """A 32-byte subkey of `secret_key` for one purpose (HKDF-SHA256, no salt: the input is
    already a high-entropy secret, and the purpose goes in `info`)."""
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"shrt:" + purpose.encode()
    ).derive(secret_key.encode())


def _fernet(secret_key: str) -> Fernet:
    # Fernet wants a url-safe base64 encoded 32-byte key.
    return Fernet(base64.urlsafe_b64encode(derive_key(secret_key, TOTP_PURPOSE)))


def encrypt_secret(secret_key: str, plaintext: str) -> str:
    """Encrypt (and authenticate) a small secret for storage, e.g. a TOTP seed."""
    return _fernet(secret_key).encrypt(plaintext.encode()).decode()


def decrypt_secret(secret_key: str, token: str) -> str | None:
    """The plaintext, or None when the token does not verify (tampered, or SECRET_KEY was
    rotated). Callers must treat None as a failure, never as an empty secret."""
    try:
        return _fernet(secret_key).decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def hmac_hex(secret_key: str, purpose: str, value: str) -> str:
    """Keyed hash (64 hex chars) of `value`: stable for the same key, useless without it."""
    return hmac.new(derive_key(secret_key, purpose), value.encode(), hashlib.sha256).hexdigest()
