# Account check

Checks which shared OAU gateway passwords are free right now.
It can also check logins on other sites that you add to `sites.json`.

Each account allows one session. The script logs in to each account in turn
and reads the gateway's answer. If the answer says "No more sessions are
allowed", the account is busy. If the login works, the account is free, and
the script logs out again right away so the free slot stays free.

## Setup

```sh
pip install requests
cp accounts.txt.example accounts.txt
# edit accounts.txt and add your username:password lines
```

Your real accounts go in `accounts.txt`. That file is ignored by git, so it
never goes to GitHub. Do not add passwords to any other file.

## Use

Run it on the device that needs the internet:

```sh
python3 gateway_check.py
```

The script reads the site list from `sites.json`. The first site is the OAU
gateway, so the command above checks the gateway by default.

When you run it, the script asks for a check mode:

```
Choose a check mode:
  1. Thorough      - 1 account at a time. Safest, slowest.
  2. Intermediate  - 2 accounts at a time. Good balance.
  3. Quick         - 3 accounts at a time. Fastest, but some answers may be unclear.
Pick 1, 2 or 3 [1]:
```

Press Enter for Thorough. In Quick mode the script is fast, but the real
gateway often gave UNCLEAR answers with 3 workers, so check the lines by hand.

Options:

| Option | What it does |
| --- | --- |
| `--keep-first` | Keep the first free session open on this device and stop |
| `--workers 1`, `2` or `3` | Try this many accounts at the same time. If you do not give it, the script asks you to pick a mode (default 1, Thorough) |
| `--delay 0.2` | Wait this many seconds between attempts (default 0.2) |
| `--insecure` | Skip the gateway's certificate check, if HTTPS gives errors |
| `--site NAME` | Pick a site from `sites.json` (default: the first site, `gateway`) |
| `--sites-file PATH` | Use a different site list (default: `sites.json` next to the script) |
| `--base-url URL` | Override the site address (default: `base_url` from the site profile). The other scheme (http/https) is tried if this one fails |
| `--resolve [HOST=]IP` | Connect to this IP for the site host name and skip DNS. Use it when DNS fails or times out. Without `HOST=`, the host name comes from the site address |

## Check other sites

Each site profile lives in `sites.json`. The script will not check a site that
is not in that file. Add a profile by hand, then run it with `--site NAME`.

A profile has these fields:

| Field | What it does |
| --- | --- |
| `name` | Name you pass to `--site` |
| `kind` | `gateway` or `login`. A gateway has one session per account; a normal login site does not |
| `base_url` | Site address, for example `https://example.com` |
| `login_path` | Path of the login page (default `login`) |
| `logout_path` | Path of the logout page (default `logout`). Set it to `""` if the site has no simple logout link |
| `user_field`, `pass_field` | Names of the login form fields. Leave them `null` to let the script guess |
| `busy_patterns` | Text on the page that means "session limit reached" (only for `gateway`) |
| `invalid_patterns` | Text on the page that means the login failed |
| `success_patterns` | Text on the page that means the login worked |

Patterns are regular expressions and are not case sensitive.
For a `login` site the result is `LOGIN WORKS`, `WRONG PASSWORD`, or
`UNCLEAR`. The script logs in again after a check and logs out again, unless
you use `--keep-first`.

This mode only handles plain HTML forms. It does not solve JavaScript forms,
CAPTCHA, or two-factor codes. Use only accounts that you are allowed to test.
Use `--workers 1` and a delay of `0.5` or more on public sites, so you do not
trigger a lockout.

## Speed

- The login page is read once at the start, not once per account.
- One connection is reused for all attempts.
- Accounts that were free on the last run are tried first.
- `--keep-first` stops at the first free account, so you do not check the rest.
- `--workers` tries a few accounts at the same time, so the check is much
  faster. With `--workers 1` the old safe way still works. With 3 workers a
  full real pass took 6.9s, but 17 of 21 answers were UNCLEAR, so Thorough is
  the safe choice. If `--workers` is not given and there is no terminal (for
  example in a script), the script uses 1.
- In `--keep-first` mode, if another worker found a free account at the same
  time, the script logs that extra session out again. Only the kept one stays open.
- The script stops if this device already has an open gateway session. Log out
  first, so the results are correct and the logout step does not cut your
  current connection.
- After a network error the script slows down by itself, then speeds up again.

## Use without internet or a login

The check needs a link to the gateway, but not the internet.
Connect the device to the INTECU WiFi without logging in.
The script first tries `https://gateway.oauife.edu.ng`.
If that times out, it tries `http://gateway.oauife.edu.ng` on its own.
Before login the hotspot answers on port 80 (http), while port 443 (https) can time out.
Links on the page that point to https are changed to the working address.

If the device has no link to the gateway at all (no WiFi, no mobile data), the check cannot run.
Use a device that is on the INTECU WiFi, or on the internet if the gateway is reachable from there.

## Notes

- The result is true only for that moment. Other students share the accounts.
- Run it on the device that needs the connection. A session is tied to the device.
- Do not use passwords you are not allowed to use.
- Do not use this tool to break into accounts or to get around CAPTCHA or bot checks.
- If an account is free and you did not use `--keep-first`, log in again by
  hand on the device that needs the internet.
- Log out when done: `https://gateway.oauife.edu.ng/logout`
