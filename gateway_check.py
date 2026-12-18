#!/usr/bin/env python3
"""Check which shared gateway passwords are free right now.

Each account allows one session. This script logs in to each account in turn,
reads the gateway's answer, and logs out again so the test does not keep a
session open. Use --keep-first to leave the first free session open on this
device.
"""

import argparse
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urljoin

try:
    import requests
except ImportError:
    raise SystemExit(
        "This script needs the 'requests' package. Install it with: pip install requests"
    )


BUSY_PATTERNS = (
    r"no more sessions",
    r"session limit",
    r"too many sessions",
    r"maximum number of sessions",
    r"already have a session",
    r"already logged in",
)
INVALID_PATTERNS = (
    r"invalid username",
    r"invalid user",
    r"invalid password",
    r"authentication fail",
    r"wrong password",
    r"incorrect password",
    r"login failed",
)


class GatewaySessionActive(Exception):
    """Raised when the device already has an open gateway session."""


class LoginPage(HTMLParser):
    """Collect the form action and input fields of the login page."""

    def __init__(self):
        super().__init__()
        self.action = None
        self.inputs = []  # (name, value, type)

    def handle_starttag(self, tag, attrs):
        attrs = {k: (v or "") for k, v in attrs}
        if tag == "form" and self.action is None:
            self.action = attrs.get("action") or None
        elif tag == "input":
            name = attrs.get("name")
            if name:
                kind = (attrs.get("type") or "text").lower()
                self.inputs.append((name, attrs.get("value", ""), kind))


def pick_fields(inputs):
    """Guess the username and password field names from the page inputs."""
    names = [
        n
        for n, _, kind in inputs
        if kind not in ("hidden", "submit", "button", "checkbox", "radio", "image")
    ]
    user = next((n for n in names if re.search(r"user|login|account", n, re.I)), "username")
    password = next((n for n in names if re.search(r"pass", n, re.I)), "password")
    return user, password


def classify(text):
    """Return 'busy', 'invalid', or None from the gateway response text."""
    low = text.lower()
    for pat in BUSY_PATTERNS:
        if re.search(pat, low):
            return "busy"
    for pat in INVALID_PATTERNS:
        if re.search(pat, low):
            return "invalid"
    return None


def fetch_login_form(session, base_url, timeout, verify):
    """Read the login page once and return what a login post needs."""
    login_url = urljoin(base_url + "/", "login")
    page = session.get(login_url, timeout=timeout, verify=verify)
    parser = LoginPage()
    parser.feed(page.text)
    if not any(kind == "password" for _, _, kind in parser.inputs):
        raise GatewaySessionActive()
    action = urljoin(page.url, parser.action or "login")
    hidden = {n: v for n, v, kind in parser.inputs if kind == "hidden"}
    user_field, pass_field = pick_fields(parser.inputs)
    return {
        "action": action,
        "hidden": hidden,
        "user_field": user_field,
        "pass_field": pass_field,
    }


def check_account(session, form, base_url, user, password, timeout, verify, keep_if_free):
    """Log in with one account, classify the result, and log out again."""
    logout_url = urljoin(base_url + "/", "logout")
    session.cookies.clear()
    try:
        data = dict(form["hidden"])
        data[form["user_field"]] = user
        data[form["pass_field"]] = password

        resp = session.post(
            form["action"], data=data, timeout=timeout, verify=verify, allow_redirects=True
        )
        body = resp.text
        result = classify(body)
        note = ""

        if result is None:
            # No error text. Call it free only when the login form is gone
            # or the page says the login worked.
            has_pw_field = bool(re.search(r'type\s*=\s*["\']?password', body, re.I))
            said_ok = bool(
                re.search(r"logged in|login successful|successfully logged", body, re.I)
            )
            if said_ok or not has_pw_field:
                result = "free"
            else:
                result = "unknown"
                note = "no clear answer from the gateway"

        if result == "free" and not keep_if_free:
            try:
                session.get(logout_url, timeout=timeout, verify=verify)
                note = "logged out again"
            except requests.RequestException as exc:
                note = f"could not log out: {exc}"

        return result, note
    finally:
        # When a session is kept open, keep its cookies so the session stays
        # valid (and so an extra free session can be logged out again).
        if not keep_if_free:
            session.cookies.clear()


def ask_workers():
    """Ask on the terminal how many accounts to try at once. Return 1, 2 or 3."""
    print("Choose a check mode:")
    print("  1. Thorough      - 1 account at a time. Safest, slowest.")
    print("  2. Intermediate  - 2 accounts at a time. Good balance.")
    print("  3. Quick         - 3 accounts at a time. Fastest, but some answers may be unclear.")
    while True:
        try:
            answer = input("Pick 1, 2 or 3 [1]: ").strip()
        except EOFError:
            print()
            return 1
        if answer in ("", "1"):
            return 1
        if answer == "2":
            return 2
        if answer == "3":
            return 3
        print("Please type 1, 2 or 3.")


def load_accounts(path):
    try:
        with open(path, encoding="utf-8") as fh:
            raw_lines = fh.read().splitlines()
    except FileNotFoundError:
        raise SystemExit(
            f"Account file not found: {path}\n"
            "Copy accounts.txt.example to accounts.txt and add your accounts."
        )
    accounts = []
    for lineno, raw in enumerate(raw_lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            user, password = line.split(":", 1)
        elif "," in line:
            user, password = line.split(",", 1)
        elif len(line.split()) == 2:
            user, password = line.split()
        else:
            raise SystemExit(f"{path}:{lineno}: expected username:password")
        user, password = user.strip(), password.strip()
        if not user or not password:
            raise SystemExit(f"{path}:{lineno}: username and password are both needed")
        accounts.append((user, password))
    if not accounts:
        raise SystemExit(f"No accounts found in {path}.")
    return accounts


def state_path(accounts_path):
    folder = os.path.dirname(os.path.abspath(accounts_path))
    return os.path.join(folder, ".gateway_check_state.json")


def load_last_free(path):
    try:
        with open(path, encoding="utf-8") as fh:
            names = json.load(fh)
    except (OSError, ValueError):
        return []
    if isinstance(names, list):
        return [n for n in names if isinstance(n, str)]
    return []


def save_last_free(path, names):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(names, fh)
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(
        description="Check which shared gateway passwords are free right now."
    )
    parser.add_argument(
        "accounts",
        nargs="?",
        default="accounts.txt",
        help="file with username:password lines (default: accounts.txt)",
    )
    parser.add_argument(
        "--base-url",
        default="https://gateway.oauife.edu.ng",
        help="gateway address (default: https://gateway.oauife.edu.ng)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.2,
        help="seconds to wait between attempts (default: 0.2)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="number of accounts to try at the same time (1, 2 or 3). "
        "If not given, the script asks on the terminal; 1 is the safe default.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="request timeout in seconds (default: 15)",
    )
    parser.add_argument(
        "--keep-first",
        action="store_true",
        help="keep the first free session open on this device and stop",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="do not verify the gateway's TLS certificate",
    )
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    verify = not args.insecure
    accounts = load_accounts(args.accounts)

    # Try accounts that were free on the last run first. A note about it is
    # in the state file next to the accounts file. Never commits secrets.
    sp = state_path(args.accounts)
    last_free = load_last_free(sp)
    if last_free:
        rank = {name: i for i, name in enumerate(last_free)}
        ordered = sorted(accounts, key=lambda item: rank.get(item[0], len(rank)))
        if any(item[0] in rank for item in ordered):
            accounts = ordered

    if args.workers is None:
        if sys.stdin.isatty():
            workers = ask_workers()
            print()
        else:
            workers = 1  # no terminal to ask, so use the safe mode
    else:
        workers = args.workers

    session = requests.Session()
    try:
        try:
            form = fetch_login_form(session, base_url, args.timeout, verify)
        except GatewaySessionActive:
            raise SystemExit(
                "This device already has an open gateway session.\n"
                "Log out first, then run the check again so the results are correct:\n"
                f"  {base_url}/logout"
            )
        except requests.RequestException as exc:
            raise SystemExit(
                f"Could not reach the gateway at {base_url}.\n"
                f"Check that this device is connected to the INTECU WiFi and try again.\n"
                f"Details: {exc}"
            )

        total = len(accounts)
        workers = max(1, min(workers, total))
        base_delay = max(0.0, args.delay)
        logout_url = urljoin(base_url + "/", "logout")

        print(
            f"Checking {total} account(s) at {base_url}. "
            f"Wait {base_delay:g}s between attempts, {workers} worker(s)."
        )
        print()

        start = time.monotonic()
        lock = threading.Lock()
        out_lock = threading.Lock()
        stop = threading.Event()
        cursor = [0]
        free_items = []  # (index, user)
        kept = [None]  # user of the kept free session in --keep-first mode
        kept_at = [start]
        fatal = [None]

        def say(text):
            with out_lock:
                print(text)

        def claim_next():
            with lock:
                if stop.is_set() or cursor[0] >= total:
                    return None
                i = cursor[0]
                cursor[0] += 1
                return i

        def run_worker(worker_id):
            session = requests.Session()
            form_local = form
            delay = base_delay
            if worker_id and base_delay > 0:
                time.sleep(base_delay * worker_id)  # stagger the start
            try:
                while not stop.is_set():
                    i = claim_next()
                    if i is None:
                        break
                    user, password = accounts[i]
                    label = f"[{i + 1}/{total}] {user}"
                    try:
                        status, note = check_account(
                            session,
                            form_local,
                            base_url,
                            user,
                            password,
                            args.timeout,
                            verify,
                            keep_if_free=args.keep_first,
                        )
                        if status == "unknown":
                            # The page may have changed. Read the form again and retry once.
                            try:
                                form_local = fetch_login_form(
                                    session, base_url, args.timeout, verify
                                )
                            except GatewaySessionActive:
                                if not stop.is_set():
                                    with lock:
                                        fatal[0] = "active"
                                    stop.set()
                                break
                            status, note = check_account(
                                session,
                                form_local,
                                base_url,
                                user,
                                password,
                                args.timeout,
                                verify,
                                keep_if_free=args.keep_first,
                            )
                    except requests.RequestException as exc:
                        status, note = "error", str(exc)

                    if status == "error":
                        # Slow down after a network error so we do not get blocked.
                        delay = min(max(delay * 2, 2.0), 15.0)
                    else:
                        delay = base_delay

                    if status == "busy":
                        line = "BUSY (session limit reached)"
                    elif status == "invalid":
                        line = "WRONG PASSWORD"
                    elif status == "free":
                        line = "FREE"
                        if args.keep_first:
                            with lock:
                                winner = kept[0] is None
                                if winner:
                                    kept[0] = user
                                    kept_at[0] = time.monotonic()
                                    stop.set()
                            if winner:
                                line += " — session kept open on this device"
                            else:
                                # Another worker already kept a free session.
                                # Log this extra one out so it stays free.
                                try:
                                    session.get(logout_url, timeout=args.timeout, verify=verify)
                                    session.cookies.clear()
                                    note = "logged out again, another free account was kept"
                                except requests.RequestException as exc:
                                    note = f"could not log out: {exc}"
                        else:
                            with lock:
                                free_items.append((i, user))
                    elif status == "unknown":
                        line = "UNCLEAR — check by hand"
                    else:
                        line = "ERROR"
                    if note:
                        line += f" ({note})"
                    say(f"{label:<28} {line}")

                    if not stop.is_set() and delay > 0:
                        time.sleep(delay)
            finally:
                session.close()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(run_worker, w) for w in range(workers)]
            for fut in futures:
                fut.result()

        if fatal[0] == "active":
            raise SystemExit(
                "This device now has an open gateway session.\n"
                "Log out first, then run the check again so the results are correct:\n"
                f"  {base_url}/logout"
            )

        if args.keep_first and kept[0] is not None:
            user = kept[0]
            save_last_free(sp, [user])
            elapsed = kept_at[0] - start
            print()
            print(f"Stopped at {user} after {elapsed:.1f}s. This device now has an open session.")
            print(f"Log out when done: {base_url}/logout")
            return 0

        free_items.sort()
        free = [user for _, user in free_items]
        save_last_free(sp, free)
        elapsed = time.monotonic() - start
        print()
        if free:
            print("Free right now: " + ", ".join(free))
            if not args.keep_first:
                print("The script logged out of each free account, so all sessions stay free.")
        else:
            print("No free account found in this pass.")
        print(f"Checked {total} account(s) in {elapsed:.1f}s ({elapsed / total:.1f}s each).")
        return 0 if free else 1
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
