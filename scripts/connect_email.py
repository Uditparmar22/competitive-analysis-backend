#!/usr/bin/env python3
"""Connect a Gmail account to demo customer a or b. The app password is typed at a hidden prompt."""
import getpass
import sys

from demo import call

if len(sys.argv) != 2 or sys.argv[1] not in ("a", "b"):
    sys.exit("usage: python3 scripts/connect_email.py a|b")

email = input("Gmail address: ").strip()
password = getpass.getpass("App password (hidden): ")
status, body = call(sys.argv[1], "PUT", "/email-connection", {"email": email, "app_password": password})
print(f"HTTP {status}: {body}")
sys.exit(status != 200)
