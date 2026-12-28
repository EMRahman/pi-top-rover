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


def draw(mood="normal", gaze=(0, 0), lid=1.0, size=(128, 64)):
    """A picture of the eyes. gaze is right and up, from -1 to 1. lid 0 is shut."""
    from PIL import Image, ImageDraw
    image = Image.new("1", size)
    pen = ImageDraw.Draw(image)
    for x, y in EYES:
        if mood == "happy":
            pen.arc((x - 21, y - 12, x + 21, y + 30), 180, 360, fill=1, width=7)
            continue
        wide, tall, pupil = (23, 29, 6) if mood == "surprised" else (20, 23, 9)
        tall = max(2, round(tall * lid))
        pen.ellipse((x - wide, y - tall, x + wide, y + tall), fill=1)
        if lid > 0.5:
            px = x + round(gaze[0] * (wide - pupil - 3))
            py = y - round(gaze[1] * (tall - pupil - 3))
            pen.ellipse((px - pupil, py - pupil, px + pupil, py + pupil), fill=0)
            pen.ellipse((px + 1, py - pupil + 2, px + 4, py - pupil + 5), fill=1)
    return image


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
    x = y = 0.0
    blink_at = time.monotonic() + 2
    glance, glance_at = (0, 0), time.monotonic() + 4
    while not ended.wait(0.07):
        now, look = time.monotonic(), wanted
        text = look.get("text")
        if text:
            if text != shown:
                screen.display_multiline_text(text, font_size=14)
                shown = text
            continue
        if now > blink_at + 0.15:
            blink_at = now + random.uniform(2, 6)
        gaze = look.get("gaze", (0, 0))
        if now > glance_at:  # Look somewhere for a moment, then back.
            glance = (0, 0) if any(glance) else (random.uniform(-1, 1), random.uniform(-0.6, 0.6))
            glance_at = now + (1 if any(glance) else random.uniform(3, 7))
        if not any(gaze):
            gaze = glance
        x += (gaze[0] - x) * 0.4
        y += (gaze[1] - y) * 0.4
        image = draw(look.get("mood", "normal"), (x, y), 0.1 if now > blink_at else 1.0, screen.size)
        if image.tobytes() != shown:
            screen.display_image(image)
            shown = image.tobytes()


if __name__ == "__main__":
    main()
