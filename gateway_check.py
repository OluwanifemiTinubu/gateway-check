#!/usr/bin/env python3
"""Check which shared passwords work right now on a site from sites.json.

Each site profile lives in sites.json. Only sites listed there are checked.
For the OAU gateway each account allows one session, so the script logs in to
each account in turn, reads the gateway's answer, and logs out again so the
test does not keep a session open. Use --keep-first to leave the first free
session open on this device.
"""

import argparse
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

try:
    import requests
except ImportError:
    raise SystemExit(
        "This script needs the 'requests' package. Install it with: pip install requests"
    )



class Site:
    """One site profile from sites.json."""

    def __init__(self, raw, path):
        if not isinstance(raw, dict):
            raise SystemExit(f"{path}: each site must be an object.")
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SystemExit(f"{path}: a site needs a name.")
        self.name = name.strip()
        base_url = raw.get("base_url")
        if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
            raise SystemExit(
                f"{path}: site '{self.name}' needs a base_url that starts with http:// or https://."
            )
        kind = raw.get("kind") or "login"
        if kind not in ("gateway", "login"):
            raise SystemExit(
                f"{path}: site '{self.name}' kind must be 'gateway' or 'login'."
            )
        self.kind = kind
        self.description = raw.get("description") or ""
        self.base_url = base_url.rstrip("/")
        self.login_path = raw.get("login_path") or "login"
        self.logout_path = raw.get("logout_path") or "logout"
        self.user_field = raw.get("user_field") or None
        self.pass_field = raw.get("pass_field") or None
        self.busy_patterns = self._patterns(raw, "busy_patterns", path)
        self.invalid_patterns = self._patterns(raw, "invalid_patterns", path)
        self.success_patterns = self._patterns(raw, "success_patterns", path)
        if not self.invalid_patterns:
            raise SystemExit(
                f"{path}: site '{self.name}' needs at least one invalid_patterns entry."
            )
        if not self.success_patterns:
            raise SystemExit(
                f"{path}: site '{self.name}' needs at least one success_patterns entry."
            )

    def _patterns(self, raw, key, path):
        value = raw.get(key) or []
        if not isinstance(value, list):
            raise SystemExit(f"{path}: site '{self.name}' {key} must be a list.")
        out = []
        for pat in value:
            if not isinstance(pat, str) or not pat:
                raise SystemExit(
                    f"{path}: site '{self.name}' {key} must hold text patterns."
                )
            try:
                out.append(re.compile(pat, re.I))
            except re.error as exc:
                raise SystemExit(
                    f"{path}: site '{self.name}' {key} has a bad pattern {pat!r}: {exc}"
                )
        return out


def load_sites(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise SystemExit(
            f"Site file not found: {path}\n"
            "Keep sites.json next to this script, or pass --sites-file."
        )
    except ValueError as exc:
        raise SystemExit(f"{path}: not valid JSON: {exc}")
    raw_sites = data.get("sites") if isinstance(data, dict) else None
    if not isinstance(raw_sites, list) or not raw_sites:
        raise SystemExit(f"{path}: expected a 'sites' list with at least one site.")
    sites = []
    seen = set()
    for raw in raw_sites:
        site = Site(raw, path)
        if site.name in seen:
            raise SystemExit(f"{path}: site name '{site.name}' is used twice.")
        seen.add(site.name)
        sites.append(site)
    return sites


def find_site(sites, name):
    if name is None:
        return sites[0]
    for site in sites:
        if site.name == name:
            return site
    names = ", ".join(s.name for s in sites)
    raise SystemExit(
        f"Site '{name}' is not in sites.json. Known sites: {names}.\n"
        "Add the site to sites.json before you check it."
    )


class GatewaySessionActive(Exception):
    """Raised when the device already has an open session."""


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


def pick_fields(inputs, site):
    """Guess the username and password field names from the page inputs."""
    names = [
        n
        for n, _, kind in inputs
        if kind not in ("hidden", "submit", "button", "checkbox", "radio", "image")
    ]
    user = next((n for n in names if re.search(r"user|login|account", n, re.I)), "username")
    password = next((n for n in names if re.search(r"pass", n, re.I)), "password")
    return site.user_field or user, site.pass_field or password


def classify(text, site):
    """Return 'busy', 'invalid', or None from the response text."""
    for pat in site.busy_patterns:
        if pat.search(text):
            return "busy"
    for pat in site.invalid_patterns:
        if pat.search(text):
            return "invalid"
    return None


def other_scheme(base_url):
    """Return the same URL with http/https swapped, or None."""
    if base_url.startswith("https://"):
        return "http://" + base_url[len("https://"):]
    if base_url.startswith("http://"):
        return "https://" + base_url[len("http://"):]
    return None


def rebase(url, base_url):
    """Keep the path and query of url, but use the scheme and host of base_url.

    The hotspot login page gives full https:// links even when it is opened
    over http://, and https is often closed before login.
    """
    parts = urlsplit(urljoin(base_url + "/", url))
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return base_url.rstrip("/") + path + query


def fetch_login_form(session, base_url, timeout, verify, site):
    """Read the login page once and return what a login post needs."""
    login_url = urljoin(base_url + "/", site.login_path)
    page = session.get(
        login_url, timeout=timeout, verify=verify, allow_redirects=False
    )
    if page.is_redirect:
        target = page.headers.get("Location", "")
        if "login" not in target.lower():
            # The site sends a device that is already logged in away from the login page.
            raise GatewaySessionActive()
        page = session.get(
            rebase(target, base_url), timeout=timeout, verify=verify,
            allow_redirects=False,
        )
    parser = LoginPage()
    parser.feed(page.text)
    if not any(kind == "password" for _, _, kind in parser.inputs):
        raise GatewaySessionActive()
    action = rebase(urljoin(page.url, parser.action or site.login_path), base_url)
    hidden = {n: v for n, v, kind in parser.inputs if kind == "hidden"}
    user_field, pass_field = pick_fields(parser.inputs, site)
    return {
        "action": action,
        "hidden": hidden,
        "user_field": user_field,
        "pass_field": pass_field,
    }


def check_account(session, form, base_url, site, user, password, timeout, verify, keep_if_free):
    """Log in with one account, classify the result, and log out again."""
    logout_url = urljoin(base_url + "/", site.logout_path) if site.logout_path else None
    session.cookies.clear()
    try:
        data = dict(form["hidden"])
        data[form["user_field"]] = user
        data[form["pass_field"]] = password

        resp = session.post(
            form["action"], data=data, timeout=timeout, verify=verify,
            allow_redirects=False,
        )
        if resp.is_redirect:
            target = resp.headers.get("Location")
            if target:
                resp = session.get(
                    rebase(target, base_url), timeout=timeout, verify=verify,
                    allow_redirects=False,
                )
        body = resp.text
        result = classify(body, site)
        note = ""

        if result is None:
            # No error text. Call it free only when the login form is gone
            # or the page says the login worked.
            has_pw_field = bool(re.search(r'type\s*=\s*["\']?password', body, re.I))
            said_ok = any(pat.search(body) for pat in site.success_patterns)
            if said_ok or not has_pw_field:
                result = "free"
            else:
                result = "unknown"
                note = "no clear answer from the site"

        if result == "free" and not keep_if_free and logout_url:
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


def state_path(accounts_path, site_name="gateway"):
    folder = os.path.dirname(os.path.abspath(accounts_path))
    if site_name == "gateway":
        return os.path.join(folder, ".gateway_check_state.json")
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", site_name)
    return os.path.join(folder, f".site_check_state_{safe}.json")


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


def install_host_pin(spec, default_host):
    """Send connections for one host name to a fixed IP address.

    Use this when DNS for the site fails or times out. The URL, the Host
    header, and the HTTPS certificate check still use the real site name.
    spec is "IP" or "HOST=IP". Returns (host, ip).
    """
    if "=" in spec:
        host, ip = spec.split("=", 1)
        host, ip = host.strip().lower(), ip.strip()
    else:
        host, ip = default_host.lower(), spec.strip()
    if not host:
        raise SystemExit(
            "--resolve needs a host name when the base URL has none. "
            "Use: --resolve HOST=IP"
        )
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        raise SystemExit(f"--resolve: '{ip}' is not an IP address.")
    real_getaddrinfo = socket.getaddrinfo

    def pinned_getaddrinfo(host_arg, *args, **kwargs):
        if isinstance(host_arg, str) and host_arg.lower() == host:
            host_arg = ip
        return real_getaddrinfo(host_arg, *args, **kwargs)

    socket.getaddrinfo = pinned_getaddrinfo
    return host, ip


def build_parser():
    parser = argparse.ArgumentParser(
        description="Check which shared passwords work right now on a site from sites.json."
    )
    parser.add_argument("accounts", nargs="?", default="accounts.txt")
    parser.add_argument(
        "--site", default=None,
        help="site name from sites.json (default: the first site, the OAU gateway)",
    )
    parser.add_argument(
        "--sites-file", default=None,
        help="path to the site list (default: sites.json next to this script)",
    )
    parser.add_argument(
        "--base-url", default=None,
        help="override the site address (for example a local test server)",
    )
    parser.add_argument(
        "--resolve", default=None, metavar="[HOST=]IP",
        help="connect to this IP for the site host name, and skip DNS (use when DNS fails)",
    )
    parser.add_argument("--delay", type=float, default=0.2)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--keep-first", action="store_true")
    parser.add_argument("--insecure", action="store_true")
    return parser


def prioritize_accounts(accounts, accounts_path, site_name="gateway"):
    last_free = load_last_free(state_path(accounts_path, site_name))
    if not last_free:
        return accounts
    rank = {name: i for i, name in enumerate(last_free)}
    if not any(item[0] in rank for item in accounts):
        return accounts
    return sorted(accounts, key=lambda item: rank.get(item[0], len(rank)))


def choose_workers(requested):
    if requested is not None:
        return requested
    if sys.stdin.isatty():
        workers = ask_workers()
        print()
        return workers
    return 1


def fetch_initial_form(session, base_url, timeout, verify, site):
    """Open the login page, trying the other scheme if the first one fails.

    On the INTECU WiFi, port 80 (http) answers before login, while 443 (https)
    can time out. No internet connection is needed for this step.
    Returns (working_base_url, form).
    """
    candidates = [base_url]
    alt = other_scheme(base_url)
    if alt:
        candidates.append(alt)
    last_exc = None
    for candidate in candidates:
        try:
            return candidate, fetch_login_form(session, candidate, timeout, verify, site)
        except GatewaySessionActive:
            raise SystemExit(
                "This device already has an open session.\n"
                "Log out first, then run the check again so the results are correct:\n"
                f"  {candidate}/{site.logout_path}"
            )
        except requests.RequestException as exc:
            last_exc = exc
    tried = " and ".join(candidates)
    raise SystemExit(
        f"Could not reach {site.name} at {tried}.\n"
        "For the OAU gateway: connect to the INTECU WiFi (you do not need to log in) and try again.\n"
        "The check needs a link to the site; with no network at all it cannot run.\n"
        f"Details: {last_exc}"
    )


class CheckRunner:
    def __init__(self, accounts, form, base_url, site, args, verify):
        self.accounts = accounts
        self.form = form
        self.site = site
        self.base_url = base_url
        self.args = args
        self.verify = verify
        self.total = len(accounts)
        self.workers = max(1, min(args.workers, self.total))
        self.base_delay = max(0.0, args.delay)
        self.logout_url = (
            urljoin(base_url + "/", site.logout_path) if site.logout_path else None
        )
        self.lock = threading.Lock()
        self.out_lock = threading.Lock()
        self.stop = threading.Event()
        self.cursor = 0
        self.free_items = []
        self.kept = None
        self.kept_at = None
        self.fatal = None

    def ok_label(self):
        return "FREE" if self.site.kind == "gateway" else "LOGIN WORKS"

    def claim_next(self):
        with self.lock:
            if self.stop.is_set() or self.cursor >= self.total:
                return None
            index = self.cursor
            self.cursor += 1
            return index

    def say(self, text):
        with self.out_lock:
            print(text)

    def check_one(self, session, form_local, user, password):
        try:
            status, note = check_account(
                session, form_local, self.base_url, self.site, user, password,
                self.args.timeout, self.verify,
                keep_if_free=self.args.keep_first,
            )
            if status != "unknown":
                return status, note, form_local
            form_local = fetch_login_form(
                session, self.base_url, self.args.timeout, self.verify, self.site
            )
            status, note = check_account(
                session, form_local, self.base_url, self.site, user, password,
                self.args.timeout, self.verify,
                keep_if_free=self.args.keep_first,
            )
            return status, note, form_local
        except GatewaySessionActive:
            return "active", "", form_local
        except requests.RequestException as exc:
            return "error", str(exc), form_local

    def record_free(self, session, index, user):
        if not self.args.keep_first:
            with self.lock:
                self.free_items.append((index, user))
            return self.ok_label(), None

        with self.lock:
            winner = self.kept is None
            if winner:
                self.kept = user
                self.kept_at = time.monotonic()
                self.stop.set()
        if winner:
            return f"{self.ok_label()} — session kept open on this device", None

        if not self.logout_url:
            return self.ok_label(), "no logout path in the site profile"
        try:
            session.get(self.logout_url, timeout=self.args.timeout, verify=self.verify)
            session.cookies.clear()
            return self.ok_label(), "logged out again, another good account was kept"
        except requests.RequestException as exc:
            return self.ok_label(), f"could not log out: {exc}"

    def status_text(self, session, status, note, index, user):
        if status == "busy":
            line = "BUSY (session limit reached)"
        elif status == "invalid":
            line = "WRONG PASSWORD"
        elif status == "free":
            line, note = self.record_free(session, index, user)
        elif status == "unknown":
            line = "UNCLEAR — check by hand"
        elif status == "active":
            line = "UNCLEAR — check by hand"
            with self.lock:
                self.fatal = "active"
            self.stop.set()
        else:
            line = "ERROR"
        if note:
            line += f" ({note})"
        return line

    def run_worker(self, worker_id):
        session = requests.Session()
        form_local = self.form
        delay = self.base_delay
        if worker_id and self.base_delay > 0:
            time.sleep(self.base_delay * worker_id)
        try:
            while not self.stop.is_set():
                index = self.claim_next()
                if index is None:
                    break
                user, password = self.accounts[index]
                status, note, form_local = self.check_one(
                    session, form_local, user, password
                )
                if status == "error":
                    delay = min(max(delay * 2, 2.0), 15.0)
                else:
                    delay = self.base_delay
                line = self.status_text(session, status, note, index, user)
                label = f"[{index + 1}/{self.total}] {user}"
                self.say(f"{label:<28} {line}")
                if not self.stop.is_set() and delay > 0:
                    time.sleep(delay)
        finally:
            session.close()

    def run(self):
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = [pool.submit(self.run_worker, worker_id)
                       for worker_id in range(self.workers)]
            for future in futures:
                future.result()


def main():
    args = build_parser().parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    sites_file = args.sites_file or os.path.join(here, "sites.json")
    site = find_site(load_sites(sites_file), args.site)
    base_url = (args.base_url or site.base_url).rstrip("/")
    if args.resolve:
        host = urlsplit(base_url).hostname or ""
        host, ip = install_host_pin(args.resolve, host)
        print(f"Using {ip} for {host} (DNS is not used for this name).")
    verify = not args.insecure
    accounts = prioritize_accounts(
        load_accounts(args.accounts), args.accounts, site.name
    )
    args.workers = choose_workers(args.workers)

    session = requests.Session()
    try:
        base_url, form = fetch_initial_form(session, base_url, args.timeout, verify, site)
        runner = CheckRunner(accounts, form, base_url, site, args, verify)
        print(f"Site: {site.name} ({base_url})")
        print(
            f"Checking {runner.total} account(s) at {base_url}. "
            f"Wait {runner.base_delay:g}s between attempts, {runner.workers} worker(s)."
        )
        print()

        start = time.monotonic()
        runner.run()

        logout_hint = f"  {base_url}/{site.logout_path}" if site.logout_path else ""
        if runner.fatal == "active":
            raise SystemExit(
                "This device now has an open session.\n"
                "Log out first, then run the check again so the results are correct:\n"
                f"{logout_hint}"
            )

        if args.keep_first and runner.kept is not None:
            save_last_free(state_path(args.accounts, site.name), [runner.kept])
            elapsed = runner.kept_at - start
            print()
            print(f"Stopped at {runner.kept} after {elapsed:.1f}s. This device now has an open session.")
            if logout_hint:
                print(f"Log out when done: {logout_hint.strip()}")
            return 0

        runner.free_items.sort()
        free = [user for _, user in runner.free_items]
        save_last_free(state_path(args.accounts, site.name), free)
        elapsed = time.monotonic() - start
        print()
        if free:
            if site.kind == "gateway":
                print("Free right now: " + ", ".join(free))
                if not args.keep_first:
                    print("The script logged out of each free account, so all sessions stay free.")
            else:
                print("Login works for: " + ", ".join(free))
                if not args.keep_first and site.logout_path:
                    print("The script logged out again after each login.")
        else:
            print("No account worked in this pass." if site.kind != "gateway"
                  else "No free account found in this pass.")
        print(f"Checked {runner.total} account(s) in {elapsed:.1f}s ({elapsed / runner.total:.1f}s each).")
        return 0 if free else 1
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
