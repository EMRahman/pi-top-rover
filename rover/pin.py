"""The PIN that lets a phone or tablet use the robot.

The first start makes up a PIN and saves it in data/pin.json. Each device types
it once and is then remembered by a cookie. To choose another PIN, change it in
that file and restart: every device then has to type the new one.

To see the PIN, press "Show it on the robot" on the page and read the robot's
screen, or on the Pi, in the robot's folder:
    python3 -m rover.pin
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

from .faces import DATA

# After this many wrong PINs in this many seconds, make everyone wait. Guessing
# a 6-digit PIN would then take months. Devices already let in don't notice.
WRONG_TRIES = 5
WRONG_SECONDS = 60


class TooManyTries(Exception):
    pass


def read(file):
    """The saved PIN and key. The messages here must never show what is in the file."""
    try:
        saved = json.loads(file.read_text())
        pin, key = str(saved["pin"]), bytes.fromhex(saved["key"])
        if not re.fullmatch("[0-9]{4,12}", pin) or len(key) < 16:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise SystemExit(
            '{} is damaged. The PIN must be 4 to 12 digits in quotes, like "pin": "482913".\n'
            "Delete the file to get a new PIN.".format(file))
    return pin, key


class Pin:
    def __init__(self, file):
        self._file = Path(file)
        self._lock = threading.Lock()
        self._wrong = []  # When each recent wrong PIN was typed.
        if not self._file.exists():
            self._create()
        self.pin, key = read(self._file)
        # The random key means a cookie can't be worked out by trying each PIN.
        self.cookie = hmac.new(key, self.pin.encode(), hashlib.sha256).hexdigest()

    def _create(self):
        self._file.parent.mkdir(parents=True, exist_ok=True)
        fresh = {"pin": "{:06d}".format(secrets.randbelow(1000000)), "key": secrets.token_hex(32)}
        # Only the person running the program may read it.
        with os.fdopen(os.open(str(self._file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            json.dump(fresh, out)

    def check(self, typed):
        """Is this the PIN?"""
        with self._lock:
            now = time.monotonic()
            self._wrong = [when for when in self._wrong if now - when < WRONG_SECONDS]
            if len(self._wrong) >= WRONG_TRIES:
                raise TooManyTries("Too many wrong PINs. Wait a minute, then try again.")
            if hmac.compare_digest(typed.encode(), self.pin.encode()):
                return True
            self._wrong.append(now)
            return False

    def knows(self, cookie):
        """Is this the cookie of a device that has typed the PIN?"""
        return hmac.compare_digest(cookie.encode(), self.cookie.encode())


def main():
    """Print the PIN and nothing else. This never makes one up: only the robot's program does."""
    file = DATA / "pin.json"
    try:
        print(read(file)[0])
    except FileNotFoundError:
        sys.exit("There is no PIN yet. Start the robot's program first: it makes one up.")
    except OSError as error:
        sys.exit("Can't read {} ({}). Run this as the same user as the robot's program.".format(
            file, error.strerror))


if __name__ == "__main__":
    main()
