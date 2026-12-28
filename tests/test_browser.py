"""Tries the page in a real browser, with the practice robot. No robot is needed.

    python3 -m unittest -v tests.test_browser

This needs Node and Chrome (or Chromium), and is skipped without them. If Chrome is
somewhere unusual, put the path of its program in CHROME.
"""

import json
import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from rover import simulator
from rover.pin import Pin
from rover.robot import DRIVE_TIMEOUT
from rover.server import make_server


def find_chrome():
    for name in (os.environ.get("CHROME"), "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                 "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium"):
        if name and shutil.which(name):
            return shutil.which(name)
    return None


NODE, CHROME = shutil.which("node"), find_chrome()
W, S, LEFT = ("KeyW", "w"), ("KeyS", "s"), ("ArrowLeft", "ArrowLeft")
SPACE, ESCAPE = ("Space", " "), ("Escape", "Escape")
CONTROL, ALT, CMD = ("ControlLeft", "Control"), ("AltLeft", "Alt"), ("MetaLeft", "Meta")


@unittest.skipUnless(NODE, "trying the page in a browser needs Node")
@unittest.skipUnless(CHROME, "trying the page in a browser needs Chrome or Chromium")
class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, folder, ignore_errors=True)
        cls.node = subprocess.Popen([NODE, str(Path(__file__).with_name("browser.mjs")), CHROME, folder],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        cls.addClassCleanup(cls.node.wait, 20)
        cls.addClassCleanup(cls.node.stdout.close)
        cls.addClassCleanup(cls.node.stdin.close)  # This makes it close Chrome.

    def setUp(self):
        self.rover = simulator.connect()
        self.told = []  # What the robot was told: when, and whether to go or stop.
        self.lost = lambda going: False  # Which commands go missing on the way.
        self.arriving = threading.Event()  # Cleared: commands are held up on the way.
        self.arriving.set()
        drive = self.rover.drive

        def told(x, y, *rest):
            going = bool(x or y)
            if self.lost(going):
                raise OSError("lost on the way")
            self.arriving.wait(10)
            self.told.append((time.monotonic(), going))
            return drive(x, y, *rest)

        self.rover.drive = told
        self.rover.start()
        self.addCleanup(self.rover.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pin = Pin(Path(folder.name) / "pin.json")
        server = make_server(self.rover, self.pin, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.arriving.set)
        self.browser("open", "http://127.0.0.1:{}/".format(server.server_address[1]), self.pin.cookie)
        self.wait_for(lambda: self.page("document.getElementById('notice').textContent") == "Practice robot")

    def browser(self, *action):
        self.node.stdin.write(json.dumps(action) + "\n")
        self.node.stdin.flush()
        reply = json.loads(self.node.stdout.readline() or '{"error": "Node stopped"}')
        if "error" in reply:
            self.fail(reply["error"])
        return reply["answer"]

    def press(self, *keys):
        for key in keys:
            self.browser("press", *key)

    def release(self, *keys):
        for key in keys:
            self.browser("release", *key)

    def page(self, expression):
        return self.browser("evaluate", expression)

    def wait_for(self, check, seconds=5.0, message=None):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, message or "took too long")
            time.sleep(0.01)

    def wheels(self):
        return self.rover._drive.left_motor._speed, self.rover._drive.right_motor._speed

    def is_going(self):
        return bool(self.told) and self.told[-1][1]

    def assert_drives(self):
        self.wait_for(lambda: self.is_going() and self.wheels() != (0, 0), message="the robot didn't move")

    def assert_stops(self, stays=0.4):
        """It is told to stop, rather than timing out, and nothing sets it off again."""
        self.wait_for(lambda: not self.is_going(), 1.5, "the robot wasn't told to stop")
        self.wait_for(lambda: self.wheels() == (0, 0), 1, "the wheels didn't stop")
        told = len(self.told)
        time.sleep(stays)  # The page repeats a "go" every 0.15 s.
        self.assertFalse([going for _, going in self.told[told:] if going], "the robot was set off again")
        self.assertEqual(self.wheels(), (0, 0))

    # --- Ordinary driving ---------------------------------------------------

    def test_press_and_release(self):
        self.press(W)
        self.assert_drives()
        self.browser("press", *W, True)  # The keyboard repeating a held key.
        time.sleep(DRIVE_TIMEOUT + 0.2)
        self.assert_drives()  # It keeps going while the key is held.
        self.browser("click", "[name=speed][value='0.6']")  # Changing speed on the way is fine.
        self.wait_for(lambda: self.wheels()[0] > 0.2)
        self.press(S)
        self.assert_stops()  # Forward and back at once.
        self.release(S)
        self.assert_drives()
        self.release(W)
        self.assert_stops()

    def test_wheel_warning_stays_until_a_new_press_works(self):
        notice = "document.getElementById('notice').textContent"
        motors = self.rover._drive
        move = motors.robot_move

        def fail_once(forward, turn):
            if not forward and not turn:  # The practice robot also uses robot_move for stop().
                return move(forward, turn)
            motors.robot_move = move
            raise OSError("loose cable")

        motors.robot_move = fail_once
        with self.assertLogs("rover", "ERROR"):
            self.press(W)
            self.wait_for(lambda: "The wheels aren't working" in self.page(notice))
        self.assert_stops()
        self.assertIn("The wheels aren't working", self.page(notice))
        self.release(W)
        self.press(W)
        self.assert_drives()
        self.wait_for(lambda: self.page(notice) == "Practice robot")
        self.release(W)
        self.assert_stops()

    def test_quick_tap(self):
        self.press(W)
        self.release(W)
        self.wait_for(lambda: self.told)
        self.assert_stops()
        self.assertAlmostEqual(self.told[-1][0] - self.told[0][0], 0.3, delta=0.12)

    def test_touch(self):
        self.browser("touch", "#drive", 0, 0.7)
        self.assert_drives()
        time.sleep(DRIVE_TIMEOUT + 0.2)
        self.assert_drives()
        self.browser("slide", "#drive", 0, 0)
        self.assert_stops()
        self.browser("slide", "#drive", 0.7, 0)
        self.assert_drives()
        self.browser("lift")
        self.assert_stops()

    def test_middle_of_the_pad_stops_at_once(self):
        self.page("""{
            const send = window.fetch, pad = document.getElementById("drive");
            window.waits = [];
            let middle = null;
            addEventListener("pointermove", event => {
                const box = pad.getBoundingClientRect();
                if (Math.abs(event.clientY - box.top - box.height / 2) < 5) middle = performance.now();
            }, true);
            window.fetch = (path, options) => {
                if (path === "/drive" && middle !== null) {
                    const { x, y } = JSON.parse(options.body);
                    if (!x && !y) { waits.push(performance.now() - middle); middle = null; }
                }
                return send(path, options);
            };
        }""")
        self.browser("touch", "#drive", 0, 0.7)
        for _ in range(5):
            time.sleep(0.1)
            self.browser("slide", "#drive", 0, 0.8)  # This sends a "go", so the stop comes soon after.
            self.browser("slide", "#drive", 0, 0)
            time.sleep(0.2)
            self.browser("slide", "#drive", 0, 0.7)
        self.browser("lift")
        waits = self.page("waits")
        self.assertEqual(len(waits), 5)
        self.assertLess(max(waits), 20, waits)  # Milliseconds. Not left until the next repeat.

    def test_letters_on_other_keyboards(self):
        # Russian, French (W is where Z is on others), and French again: the key where W is on others.
        for key, drives in ((("KeyW", "ц"), True), (("KeyZ", "w"), True), (("KeyW", "z"), False)):
            with self.subTest(key):
                self.told.clear()
                self.press(key)
                if drives:
                    self.assert_drives()
                self.release(key)
                self.assert_stops()
                self.assertEqual(bool(self.told), drives)

    # --- Letting go while something else is going on ------------------------

    def test_release_after_focusing_a_box_or_slider(self):
        self.browser("click", "#openAdjust")
        for box in ("#text", "#height"):
            with self.subTest(box):
                self.press(W)
                self.assert_drives()
                self.browser("click", box)
                self.assert_stops()
                self.release(W)
                self.assert_stops()
                self.browser("click", "#showLines")  # Take the focus away again.
                self.press(W)  # Driving still works.
                self.assert_drives()
                self.release(W)
                self.assert_stops()

    def test_release_with_a_modifier(self):
        for modifier, changed in ((CONTROL, "w"), (ALT, "∑"), (CMD, "w")):
            with self.subTest(modifier[1]):
                self.press(W)
                self.assert_drives()
                self.press(modifier)
                self.assert_stops()
                if modifier != CMD:  # A Mac never says that a key was let go while Cmd is down.
                    self.release(("KeyW", changed))
                self.release(modifier)
                self.assert_stops()
                told = len(self.told)
                self.press(modifier, W)  # A shortcut, not driving.
                self.release(modifier, W)
                self.assert_stops()
                self.assertEqual(len(self.told), told)

    def test_camera_stops_turning(self):
        def assert_turns(turns):
            before = self.rover._wanted_look
            time.sleep(0.3)
            self.assertEqual(self.rover._wanted_look != before, turns)

        for name, interrupt in (("text", lambda: self.browser("click", "#text")), ("alt", lambda: self.press(ALT)),
                                ("speed", lambda: self.browser("click", "[name=speed][value='0.35']"))):
            with self.subTest(name):
                self.press(("KeyC", "c"))
                self.release(("KeyC", "c"))
                self.press(LEFT)
                time.sleep(0.3)
                assert_turns(True)
                interrupt()
                self.release(LEFT, ALT)
                time.sleep(0.2)
                assert_turns(False)
                self.browser("click", "#showLines")

    def test_release_on_the_pin_page(self):
        cookie, self.pin.cookie = self.pin.cookie, "changed"
        self.press(W)
        self.wait_for(lambda: self.page("!document.getElementById('lock').hidden"))
        self.release(W)
        self.pin.cookie = cookie
        time.sleep(0.4)
        self.assertFalse(self.is_going())
        self.assertEqual(self.wheels(), (0, 0))

    def test_no_order_of_events_leaves_it_moving(self):
        places = ["#text", "#height", "#showLines", "[name=speed][value='0.35']"]
        self.browser("click", "#openAdjust")
        for seed in range(12):
            chance, held, done = random.Random(seed), [], []
            for _ in range(8):
                kind = chance.choice(("press", "press", "release", "click", "pause"))
                free = [key for key in (W, S, LEFT, CONTROL, ALT, CMD) if key not in held]
                if kind == "press" and free:
                    key = chance.choice(free)
                    held.append(key)
                    self.press(key)
                    done.append("+" + key[1])
                elif kind == "release" and held:
                    self.let_go(held, held.pop(chance.randrange(len(held))), done)
                elif kind == "click":
                    done.append(chance.choice(places))
                    self.browser("click", done[-1])
                else:
                    time.sleep(chance.choice((0, 0.05, 0.35)))
            while held:
                self.let_go(held, held.pop(chance.randrange(len(held))), done)
            with self.subTest(seed=seed, events=" ".join(done)):
                time.sleep(0.35)  # A last quick tap may still have its 0.3 s to run.
                self.assert_stops(0.3)
                look = self.rover._wanted_look
                time.sleep(0.1)
                self.assertEqual(self.rover._wanted_look, look)

    def let_go(self, held, key, done):
        if CMD in held and key in (W, S, LEFT):
            return done.append("(-" + key[1] + ")")  # A Mac doesn't tell the page.
        self.release(key)
        done.append("-" + key[1])

    # --- Space and Escape ---------------------------------------------------

    def test_space_and_escape_stop_at_once(self):
        self.page("document.getElementById('autoStop').focus()")
        for key in (SPACE, ESCAPE):
            with self.subTest(key[0]):
                self.press(W)
                self.assert_drives()
                self.press(key)
                self.browser("press", *key, True)
                self.release(key)
                self.assert_stops()
                self.browser("press", *W, True)  # Still held: it takes a new press.
                self.assert_stops()
                self.release(W)

                self.browser("touch", "#drive", 0, 0.7)
                self.assert_drives()
                self.press(key)
                self.release(key)
                self.assert_stops()
                self.browser("slide", "#drive", 0, 0.8)
                self.assert_stops()
                self.browser("lift")
                self.page("document.getElementById('autoStop').focus()")
        self.assertTrue(self.rover.auto_stop)  # Stopping with Space didn't press the button,
        self.press(SPACE)
        self.release(SPACE)
        self.wait_for(lambda: not self.rover.auto_stop)  # but when nothing moves it does.

    def test_typing_still_works(self):
        self.browser("click", "#text")
        for key in (W, SPACE, ("KeyA", "a"), ESCAPE):
            self.press(key)
            self.release(key)
        self.assertEqual(self.page("document.getElementById('text').value"), "w a")
        self.assertEqual(self.told, [])

    # --- When the Wi-Fi lets it down ----------------------------------------

    def test_lost_stop_is_sent_again(self):
        self.press(W)
        time.sleep(0.4)
        self.assert_drives()
        lost = []
        self.lost = lambda going: not going and len(lost) < 2 and not lost.append(1)
        with self.assertLogs(level="ERROR"):
            self.release(W)
            let_go = time.monotonic()
            self.wait_for(lambda: not self.is_going())
        self.assertEqual(len(lost), 2)
        self.assertLess(self.told[-1][0] - let_go, DRIVE_TIMEOUT - 0.1)

    def test_a_new_press_ends_the_attempts_to_stop(self):
        lost = []
        self.lost = lambda going: not going and not lost.append(time.monotonic())
        with self.assertLogs(level="ERROR"):
            self.press(W)
            time.sleep(0.4)
            self.release(W)
            self.wait_for(lambda: lost)
            self.press(W)
            time.sleep(0.05)  # For one that was already on its way.
            tries = len(lost)
            time.sleep(0.5)
            self.assertEqual(len(lost), tries)
            self.assert_drives()
            self.release(W)
            time.sleep(1)
        self.assertLessEqual(len(lost) - tries, 5)  # It doesn't try for ever.

    def test_late_commands_cannot_set_it_off_again(self):
        notice = "document.getElementById('notice').textContent"
        self.press(W)
        self.assert_drives()
        self.arriving.clear()
        self.wait_for(lambda: self.wheels() == (0, 0))  # It stops by itself.
        time.sleep(0.2)
        self.arriving.set()  # Everything sent since then now arrives, with the key still down.
        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            self.assertEqual(self.wheels(), (0, 0))
            time.sleep(0.01)
        self.assertIn("Let go, then press again", self.page(notice))
        self.assert_stops()
        self.release(W)
        self.press(W)
        self.assert_drives()
        self.assertNotIn("Let go", self.page(notice))
        self.release(W)
        self.assert_stops()


if __name__ == "__main__":
    unittest.main()
