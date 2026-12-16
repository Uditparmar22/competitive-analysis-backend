#!/usr/bin/env python3
"""Walks through the assignment's demonstration using only the public API.

  python3 scripts/demo.py setup                    create customers A and B
  python3 scripts/connect_email.py a  (then b)     connect their Gmail accounts
  python3 scripts/demo.py analyze ADDR_A ADDR_B    submit both at once, save the reports
  python3 scripts/demo.py deliver                  email each customer's latest report
  python3 scripts/demo.py isolation                customer A tries to use B's data
  python3 scripts/demo.py failure                  a competitor whose website doesn't exist

API keys and reports are kept in .demo/, which git ignores.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / ".demo"
API = os.environ.get("API_URL", "http://localhost:8000")


def call(customer: str, method: str, path: str, body: dict | None = None):
    key_file = STATE / f"key_{customer}"
    if not key_file.exists():
        sys.exit("Run: python3 scripts/demo.py setup")
    request = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {key_file.read_text().strip()}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status, text, kind = response.status, response.read().decode(), response.headers.get_content_type()
    except urllib.error.HTTPError as error:
        status, text, kind = error.code, error.read().decode(), error.headers.get_content_type()
    return status, json.loads(text) if kind == "application/json" and text else text


def wait(customer: str, path: str, finished: tuple, timeout: int = 900) -> dict:
    last, deadline = None, time.time() + timeout
    while time.time() < deadline:
        status, body = call(customer, "GET", path)
        if status != 200:
            sys.exit(f"HTTP {status}: {body}")
        if body["status"] != last:
            last = body["status"]
            print(f"  customer {customer.upper()}: {last}")
        if last in finished:
            return body
        time.sleep(3)
    sys.exit("Timed out waiting")


def latest_completed(customer: str) -> dict:
    for analysis in call(customer, "GET", "/analyses")[1]:
        if analysis["status"] == "completed":
            return analysis
    sys.exit(f"Customer {customer.upper()} has no completed analysis. Run: python3 scripts/demo.py analyze ...")


def submit(customer: str, sample: str, recipient: str | None = None) -> dict:
    body = json.loads((ROOT / "samples" / sample).read_text())
    if recipient:
        body["recipient_email"] = recipient
    status, analysis = call(customer, "POST", "/analyses", body)
    if status != 202:
        sys.exit(f"HTTP {status}: {analysis}")
    print(f"  customer {customer.upper()}: submitted {analysis['id']}")
    return analysis


def setup() -> None:
    STATE.mkdir(mode=0o700, exist_ok=True)
    for customer in ("a", "b"):
        key_file = STATE / f"key_{customer}"
        if key_file.exists():
            print(f"Customer {customer.upper()} already exists")
            continue
        created = subprocess.run(
            ["docker", "compose", "exec", "-T", "backend", "python", "-m", "app.cli", f"Customer {customer.upper()}"],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        key_file.touch(mode=0o600)
        key_file.write_text(created.stdout)
        print(f"Customer {customer.upper()} created")


def analyze(recipient_a: str, recipient_b: str) -> None:
    runs = {"a": submit("a", "customer_a.json", recipient_a), "b": submit("b", "customer_b.json", recipient_b)}
    for customer, analysis in runs.items():
        done = wait(customer, f"/analyses/{analysis['id']}", ("completed", "failed"))
        if done["error"]:
            print(f"  {done['error']['code']}: {done['error']['message']}")
            continue
        for fmt in ("html", "md", "json"):
            report = call(customer, "GET", f"{done['report_url']}?format={fmt}")[1]
            text = json.dumps(report, indent=2, ensure_ascii=False) if fmt == "json" else report
            (STATE / f"report_{customer}.{fmt}").write_text(text)
        print(f"  saved .demo/report_{customer}.html, .md and .json")


def deliver() -> None:
    for customer in ("a", "b"):
        analysis = latest_completed(customer)
        status, delivery = call(customer, "POST", f"/analyses/{analysis['id']}/deliveries")
        if status != 202:
            print(f"  customer {customer.upper()}: HTTP {status}: {delivery['detail']}")
            continue
        done = wait(customer, f"/deliveries/{delivery['id']}", ("sent", "failed"), 180)
        print(f"    FROM {done['sender_email']} TO {done['recipient_email']}")
        print(f"    Message-ID {done['message_id']}" if done["status"] == "sent" else f"    {done['error']}")
        after = call(customer, "GET", f"/analyses/{analysis['id']}")[1]
        print(f"    analysis: {after['status']}, email: {after['email_delivery']['status']}")


def isolation() -> None:
    target = latest_completed("b")["id"]
    sample = json.loads((ROOT / "samples" / "customer_a.json").read_text())
    attempts = [
        ("read B's analysis", "GET", f"/analyses/{target}", None, 404),
        ("read B's report", "GET", f"/analyses/{target}/report", None, 404),
        ("send B's report", "POST", f"/analyses/{target}/deliveries", None, 404),
        ("submit as another customer", "POST", "/analyses", {**sample, "customer_id": "customer-b"}, 422),
    ]
    for label, method, path, body, expected in attempts:
        status, _ = call("a", method, path, body)
        print(f"  A tries to {label}: HTTP {status} {'(blocked)' if status == expected else '(UNEXPECTED)'}")


def failure() -> None:
    analysis = submit("a", "failure_unreachable_competitor.json")
    print(" ", wait("a", f"/analyses/{analysis['id']}", ("completed", "failed"))["error"])


if __name__ == "__main__":
    commands = {"setup": (setup, 0), "analyze": (analyze, 2), "deliver": (deliver, 0),
                "isolation": (isolation, 0), "failure": (failure, 0)}
    command, count = commands.get(sys.argv[1] if len(sys.argv) > 1 else "", (None, 0))
    if not command or len(sys.argv) != 2 + count:
        sys.exit(__doc__)
    command(*sys.argv[2:])
