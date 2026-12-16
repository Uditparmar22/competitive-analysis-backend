"""Starts the one shared n8n workflow."""
from datetime import UTC, datetime, timedelta

import httpx
import jwt

from ..config import settings


class N8nUnavailable(Exception):
    pass


def trigger(action: str, payload: dict) -> None:
    # n8n keeps request headers in its execution history, so the token is short-lived.
    now = datetime.now(UTC)
    token = jwt.encode(
        {"iss": "backend", "iat": now, "exp": now + timedelta(seconds=60)},
        settings.n8n_webhook_jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    try:
        response = httpx.post(
            settings.n8n_webhook_url,
            json={"action": action, **payload},
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise N8nUnavailable(f"n8n rejected the request (HTTP {exc.response.status_code})") from exc
    except httpx.HTTPError as exc:
        raise N8nUnavailable(f"n8n could not be reached ({type(exc).__name__})") from exc
