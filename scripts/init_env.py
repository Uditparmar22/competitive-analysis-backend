#!/usr/bin/env python3
"""Create .env from .env.example, generating every secret except the Gemini key."""
import base64
import os
import secrets
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
target = root / ".env"
if target.exists():
    sys.exit(".env already exists; not overwriting it.")

generated = {
    "POSTGRES_PASSWORD": secrets.token_hex(24),
    "CREDENTIAL_ENCRYPTION_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
    "N8N_WEBHOOK_JWT_SECRET": secrets.token_hex(32),
    "INTERNAL_SERVICE_TOKEN": secrets.token_hex(32),
    "N8N_ENCRYPTION_KEY": secrets.token_hex(32),
}
lines = []
for line in (root / ".env.example").read_text().splitlines():
    name = line.split("=", 1)[0]
    lines.append(f"{name}={generated[name]}" if name in generated else line)

fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as handle:
    handle.write("\n".join(lines) + "\n")
print("Created .env. Now set GEMINI_API_KEY in it.")
