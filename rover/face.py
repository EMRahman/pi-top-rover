"""The robot's face: two eyes on the pi-top's little screen.

The eyes run as a separate small program, because pi-top's own menu only comes
back on the screen when the program that borrowed it ends. Face, below, starts
it while the robot is in use, tells it what to show, and ends it afterwards.
"""

import json
import logging
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger("face")

EYES = ((36, 32), (92, 32))  # The middle of each eye, on a 128 x 64 screen.
RETRY = 10.0
STARTED = 3.0  # Seconds the eyes must run before an earlier problem is forgotten.

# Falling asleep and waking up, as (seconds since it began, value) pairs.
DROOP = ((0, 1), (1.6, 0.5), (2.3, 0), (2.6, 0), (3.5, 0.4), (5, 0))  # How open the eyes are.
OPENED = 1.8  # Seconds they take to open.
OPENING = ((0, 0), (OPENED, 1), (2.1, 1), (2.3, 0), (2.5, 1), (2.8, 1), (3, 0), (3.2, 1))
GLANCES = ((3.3, 0), (3.6, -1), (4.2, -1), (4.6, 1), (5.2, 1), (5.5, 0))  # Left, then right.
WIDE = ((5.6, 0), (5.8, 1), (6.4, 1), (6.7, 0))
AWAKE = 6.8  # When it has finished waking up.
SNORES = (5, 6.6)  # When each "z" sets off.
SNORE_TIME = 3.2  # Seconds a "z" takes to drift away.


def draw(mood="normal", gaze=(0, 0), lid=1.0, size=(128, 64), wide=0.0, snores=()):
    """A picture of the eyes. gaze is right and up, from -1 to 1. lid 0 is shut.

    When sleepy, the top lids come down, wide goes from 0 to 1, and snores says how far
    each "z" has drifted, from 0 to 1.
    """
    from PIL import Image, ImageDraw
    image = Image.new("1", size)
    pen = ImageDraw.Draw(image)
    for x, y in EYES:
        if mood == "happy":
            pen.arc((x - 21, y - 12, x + 21, y + 30), 180, 360, fill=1, width=7)
            continue
        if mood == "sleepy":
            across, tall, pupil = 20 + 3 * wide, 23 + 6 * wide, 9 - 3 * wide
            eye = (x - across, y - tall, x + across, y + tall)
            pen.ellipse(eye, fill=1)
            px, py = x + gaze[0] * (across - pupil - 3), y - gaze[1] * (tall - pupil - 3)
            pen.ellipse((px - pupil, py - pupil, px + pupil, py + pupil), fill=0)
            pen.ellipse((px + 1, py - pupil + 2, px + 4, py - pupil + 5), fill=1)
            if lid < 1:
                pen.rectangle((x - 24, 0, x + 24, y - tall + 2 * tall * (1 - lid)), fill=0)
                pen.arc(eye, 30, 150, fill=1, width=4)  # What is left of a shut eye.
            continue
        wide, tall, pupil = (23, 29, 6) if mood == "surprised" else (20, 23, 9)
        tall = max(2, round(tall * lid))
        pen.ellipse((x - wide, y - tall, x + wide, y + tall), fill=1)
        if lid > 0.5:
            px = x + round(gaze[0] * (wide - pupil - 3))
            py = y - round(gaze[1] * (tall - pupil - 3))
            pen.ellipse((px - pupil, py - pupil, px + pupil, py + pupil), fill=0)
            pen.ellipse((px + 1, py - pupil + 2, px + 4, py - pupil + 5), fill=1)
    for part in snores:
        big, left, top = round(5 + 5 * part), round(62 + 24 * part), round(30 - 27 * part)
        pen.line([(left, top), (left + big, top), (left, top + big), (left + big, top + big)], fill=1, width=2)
    return image


def along(path, seconds):
    """The value at this moment, moving smoothly from each point of the path to the next."""
    before = path[0]
    for after in path:
        if seconds < after[0]:
            part = max(0, seconds - before[0]) / max(0.01, after[0] - before[0])
            return before[1] + (after[1] - before[1]) * part * part * (3 - 2 * part)
        before = after
    return before[1]


class Eyes:
    """Works out what the eyes do from one moment to the next, given what is wanted.

    Falling asleep and waking up each play once, from the first picture that can show
    them. Each starts from how open the eyes are, so one can turn into the other.
    """

    def __init__(self, now):
        self._x = self._y = self._wide = 0.0
        self._lid = 1.0
        self._doing = None  # "asleep" or "waking"
        self._began = self._from = 0.0
        self._was_waking = None  # None: nothing has been shown yet.
        self._blink_at = now + 2
        self._glance, self._glance_at = (0, 0), now + 4

    def next(self, look, now):
        """What to show now: some words, or what to give draw()."""
        self._change(look, now)
        if self._doing:
            return self._play(now - self._began)
        if look.get("text"):
            return look["text"]
        if now > self._blink_at + 0.15:
            self._blink_at = now + random.uniform(2, 6)
        gaze = look.get("gaze", (0, 0))
        if now > self._glance_at:  # Look somewhere for a moment, then back.
            away = any(self._glance)
            self._glance = (0, 0) if away else (random.uniform(-1, 1), random.uniform(-0.6, 0.6))
            self._glance_at = now + (random.uniform(3, 7) if away else 1)
        self._turn(gaze if any(gaze) else self._glance)
        self._lid = 1.0
        return {"mood": look.get("mood", "normal"), "gaze": (self._x, self._y),
                "lid": 0.1 if now > self._blink_at else 1.0}

    def _change(self, look, now):
        waking, doing = bool(look.get("waking")), self._doing
        if look.get("mood") == "asleep":
            doing = "asleep"
        elif waking and not self._was_waking:
            doing = "waking"
            if self._was_waking is None:
                self._lid = 0.0  # The eyes have only just started, so they start shut.
        elif doing == "asleep":
            doing = None
        elif doing == "waking":
            # Something to show doesn't have to wait for more than the eyes to open.
            busy = look.get("text") or look.get("mood", "normal") != "normal"
            if now - self._began >= (OPENED if busy else AWAKE):
                doing = None
        self._was_waking = waking
        if doing != self._doing:
            self._doing, self._began, self._from = doing, now, self._lid
            self._blink_at, self._glance, self._glance_at = now + 2, (0, 0), now + 4

    def _play(self, seconds):
        snores = []
        if self._doing == "asleep":
            self._lid, gaze, wide = self._from * along(DROOP, seconds), (0, -0.4), 0
            snores = [(seconds - start) / SNORE_TIME for start in SNORES if 0 <= seconds - start < SNORE_TIME]
        else:
            self._lid, gaze, wide = along(OPENING, seconds), (along(GLANCES, seconds), 0), along(WIDE, seconds)
            if seconds < OPENED:
                self._lid = self._from + (1 - self._from) * self._lid
        self._turn(gaze)
        self._wide += (wide - self._wide) * 0.6
        return {"mood": "sleepy", "gaze": (self._x, self._y), "lid": self._lid, "wide": self._wide, "snores": snores}

    def _turn(self, gaze):
        self._x += (gaze[0] - self._x) * 0.4
        self._y += (gaze[1] - self._y) * 0.4


class Face:
    """Shows whatever look() asks for: None for nothing, or mood, gaze and text."""

    def __init__(self, look, command=(sys.executable, "-u", "-m", "rover.face")):
        self._look = look
        self._command = command
        self._child = None
        self.problem = None
        threading.Thread(target=self._run, name="face", daemon=True).start()

    def _run(self):
        sent, started = None, 0.0
        while True:
            time.sleep(0.1)
            try:
                wanted = self._look()
                if wanted is None:
                    self._stop()
                    continue
                if self._child is None:
                    # Its own session, so that Ctrl+C is left to the main program.
                    self._child = subprocess.Popen(
                        self._command, stdin=subprocess.PIPE, text=True, start_new_session=True,
                        cwd=str(Path(__file__).resolve().parent.parent))
                    sent, started = None, time.monotonic()
                if self._child.poll() is not None:
                    raise RuntimeError("The program that draws the eyes stopped")
                if wanted != sent:
                    self._child.stdin.write(json.dumps(wanted) + "\n")
                    self._child.stdin.flush()
                    sent = wanted
                if time.monotonic() - started > STARTED:
                    self.problem = None
            except Exception as error:
                if self.problem is None:
                    log.exception("Could not show the eyes; retrying")
                self.problem = str(error) or type(error).__name__
                self._stop()
                time.sleep(RETRY)

    def _stop(self):
        child, self._child = self._child, None
        if child is None:
            return
        try:
            child.stdin.close()  # The program ends when nothing more can come.
        except OSError:
            pass
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def main():
    """The separate program: draw the eyes until the input ends."""
    wanted = {}
    ended = threading.Event()

    def listen():
        nonlocal wanted
        for line in sys.stdin:
            wanted = json.loads(line)
        ended.set()

    threading.Thread(target=listen, daemon=True).start()
    from pitop import Miniscreen
    screen = Miniscreen()

    shown = None
    eyes = Eyes(time.monotonic())
    while not ended.wait(0.07):
        if not wanted:
            continue
        show = eyes.next(wanted, time.monotonic())
        if isinstance(show, str):
            if show != shown:
                screen.display_multiline_text(show, font_size=14)
                shown = show
            continue
        image = draw(size=screen.size, **show)
        if image.tobytes() != shown:
            screen.display_image(image)
            shown = image.tobytes()


if __name__ == "__main__":
    main()
