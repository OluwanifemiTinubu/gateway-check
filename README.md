# OAU gateway check

Checks which shared OAU gateway passwords are free right now.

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

Options:

| Option | What it does |
| --- | --- |
| `--keep-first` | Keep the first free session open on this device and stop |
| `--workers 3` | Try this many accounts at the same time (default 3; use `1` for the old safe way) |
| `--delay 0.2` | Wait this many seconds between attempts (default 0.2) |
| `--insecure` | Skip the gateway's certificate check, if HTTPS gives errors |
| `--base-url URL` | Use a different gateway address (default `https://gateway.oauife.edu.ng`) |

## Speed

- The login page is read once at the start, not once per account.
- One connection is reused for all attempts.
- Accounts that were free on the last run are tried first.
- `--keep-first` stops at the first free account, so you do not check the rest.
- `--workers` tries a few accounts at the same time, so the check is much
  faster. Start with `--workers 1` to check the normal speed, then try 2.
- In `--keep-first` mode, if another worker found a free account at the same
  time, the script logs that extra session out again. Only the kept one stays open.
- The script stops if this device already has an open gateway session. Log out
  first, so the results are correct and the logout step does not cut your
  current connection.
- After a network error the script slows down by itself, then speeds up again.

## Notes

- The result is true only for that moment. Other students share the accounts.
- Run it on the device that needs the connection. A session is tied to the device.
- Do not use passwords you are not allowed to use.
- If an account is free and you did not use `--keep-first`, log in again by
  hand on the device that needs the internet.
- Log out when done: `https://gateway.oauife.edu.ng/logout`
