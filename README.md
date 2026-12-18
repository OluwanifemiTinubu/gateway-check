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
| `--base-url URL` | Use a different gateway address (default `https://gateway.oauife.edu.ng`) |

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

## Notes

- The result is true only for that moment. Other students share the accounts.
- Run it on the device that needs the connection. A session is tied to the device.
- Do not use passwords you are not allowed to use.
- If an account is free and you did not use `--keep-first`, log in again by
  hand on the device that needs the internet.
- Log out when done: `https://gateway.oauife.edu.ng/logout`
