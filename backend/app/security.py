import base64
import hashlib
import hmac
import os
import secrets
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends, HTTPException, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import Customer

NONCE_BYTES = 12


def new_api_key() -> str:
    return "ca_" + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    # Plain SHA-256 is enough here: keys are 256-bit random values, not guessable passwords.
    return hashlib.sha256(key.encode()).hexdigest()


def _cipher() -> AESGCM:
    return AESGCM(base64.b64decode(settings.credential_encryption_key.get_secret_value()))


def encrypt_for_customer(plaintext: str, customer_id: uuid.UUID) -> bytes:
    """Encrypt with the customer ID as associated data, so it only decrypts for that customer."""
    nonce = os.urandom(NONCE_BYTES)
    return nonce + _cipher().encrypt(nonce, plaintext.encode(), customer_id.bytes)


def decrypt_for_customer(blob: bytes, customer_id: uuid.UUID) -> str:
    return _cipher().decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], customer_id.bytes).decode()


bearer = HTTPBearer(auto_error=False, description="Customer API key")
service_token = APIKeyHeader(name="X-Service-Token", auto_error=False)


def current_customer(
    credentials: HTTPAuthorizationCredentials | None = Security(bearer),
    db: Session = Depends(get_db),
) -> Customer:
    """The only place a customer is identified. Nothing else in a request can select one."""
    if credentials:
        key_hash = hash_api_key(credentials.credentials)
        customer = db.scalar(select(Customer).where(Customer.api_key_hash == key_hash))
        if customer:
            return customer
    raise HTTPException(401, "Missing or invalid API key", headers={"WWW-Authenticate": "Bearer"})


def require_service_token(token: str | None = Security(service_token)) -> None:
    expected = settings.internal_service_token.get_secret_value()
    if not token or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(401, "Invalid service token")
