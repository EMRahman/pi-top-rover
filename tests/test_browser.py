"""Tries the page in a real browser, with the practice robot. No robot is needed.

    python3 -m unittest -v tests.test_browser

This needs Node and Chrome (or Chromium), and is skipped without them. If Chrome is
somewhere unusual, put the path of its program in CHROME.
"""

import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from rover import simulator
from rover.pin import Pin
from rover.robot import DRIVE_TIMEOUT, BusyError, Gauge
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
D, RIGHT, TAB = ("KeyD", "d"), ("ArrowRight", "ArrowRight"), ("Tab", "Tab")
E, A, UP, DOWN = ("KeyE", "e"), ("KeyA", "a"), ("ArrowUp", "ArrowUp"), ("ArrowDown", "ArrowDown")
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
        newest, counting = {}, threading.Lock()  # The number of each page's newest command.
        self.lost = lambda going: False  # Which commands go missing on the way.
        self.arriving = threading.Event()  # Cleared: commands are held up on the way.
        self.arriving.set()
        drive = self.rover.drive

        def told(x, y, *rest):
            going = bool(x or y)
            if self.lost(going):
                raise OSError("lost on the way")
            self.arriving.wait(10)
            client, seq = rest[1:3]
            with counting:
                # The robot ignores a "go" that a newer command has overtaken on the way.
                if not going or seq > newest.get(client, -1):
                    self.told.append((time.monotonic(), going))
                newest[client] = max(seq, newest.get(client, -1))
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

    def test_faces_shows_file_warning_and_startup_error(self):
        warning = "people.json was damaged. I kept it as data/faces/people-old.json."
        self.rover.greeter.warning = warning
        self.wait_for(lambda: self.page("document.getElementById('notice').textContent") == warning)
        self.page("document.getElementById('faces').click()")
        self.wait_for(lambda: self.page("document.getElementById('faceWarning').textContent") == warning)
        self.assertFalse(self.page("document.getElementById('faceWarning').hidden"))
        self.page("document.getElementById('done').click()")
        self.rover.greeter = None
        self.page("document.getElementById('faces').click()")
        self.wait_for(lambda: self.page("document.getElementById('faceStatus').textContent")
                      == "Face recognition couldn't start.")

    def test_bad_wheel(self):
        def says():
            return self.page("document.getElementById('notice').textContent")

        # It must stand still for a moment first, to learn what its gyroscope says then.
        self.wait_for(lambda: self.rover._wheel_check._offset)
        self.press(D)  # Turning on the spot teaches the robot which way up its gyroscope is.
        time.sleep(2)
        self.release(D)
        self.rover._drive.right_motor.grip = 0.4
        self.browser("click", "[name=speed][value='0.6']")
        self.press(S)
        self.wait_for(lambda: says().startswith("The right wheel isn't keeping up."), 10)
        self.assert_drives()  # It only warns: the driver decides when to stop.
        self.release(S)
        self.assert_stops()

    def test_adjust_says_how_the_wheel_check_stands(self):
        def says(words):
            self.wait_for(lambda: self.page("document.getElementById('slipCheck').innerText")
                          == "Loose-wheel check: " + words, message=words)

        self.page("document.getElementById('adjust').hidden = false")
        says("leave the robot still for a few seconds")
        says("turn on the spot for 3 seconds to finish")
        self.press(D)  # At Slow, which the page starts with.
        time.sleep(3)
        self.release(D)
        self.assert_stops()
        says("ready")
        self.rover._gyro_failed = True
        gyro, self.rover._gyro = self.rover._gyro, mock.Mock(side_effect=OSError("loose cable"))
        says("the gyroscope isn't working")
        self.rover._gyro = gyro
        says("ready")
        self.rover._gyro = None
        says("no gyroscope, so it can't notice a wheel slipping")

    def test_speedometer(self):
        def reading():
            return self.page("document.getElementById('speedometer').innerText.replace(/\\s+/g, ' ')")

        def tap():
            self.browser("touch", "#speedometer")
            self.browser("lift")

        self.wait_for(lambda: reading() == "0.0 kph")
        self.press(W)
        self.wait_for(lambda: reading() == "0.3 kph")
        tap()
        self.wait_for(lambda: reading() == "0.2 mph")
        self.release(W)
        self.wait_for(lambda: reading() == "0.0 mph", 0.5)
        self.reload()
        self.assertEqual(reading(), "0.0 mph")
        self.browser("click", "[name=speed][value='0.6']")
        self.press(S)
        self.wait_for(lambda: reading() == "0.6 mph back")
        self.release(S)
        self.wait_for(lambda: reading() == "0.0 mph")
        self.page("""{
            const send = window.fetch;
            window.fetch = (path, options) => path.startsWith("/state")
                ? Promise.reject(new Error("offline")) : send(path, options);
        }""")
        self.wait_for(lambda: reading() == "— mph")

    def test_speed_rounding(self):
        self.page("""{
            const send = window.fetch;
            window.fetch = (path, options) => path.startsWith("/state")
                ? new Promise(() => {}) : send(path, options);
        }""")
        time.sleep(0.3)
        for factor, unit in ((3.6, "kph"), (3600 / 1609.344, "mph")):
            for value, expected in ((0.249, "0.2"), (0.251, "0.3"), (1.049, "1.0"), (1.051, "1.1")):
                self.page("showSpeed({})".format(value / factor))
                self.assertEqual(self.page("document.getElementById('speedometer').innerText.split(/\\s+/)"), [expected, unit])
            self.browser("click", "#speedometer")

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

    def test_follow_face_switch(self):
        pressed = "document.getElementById('followFace').getAttribute('aria-pressed')"
        notice = "document.getElementById('notice').textContent"
        self.assertEqual(self.page(pressed), "false")
        self.browser("click", "#followFace")
        self.wait_for(lambda: self.rover.greeter.following)
        self.wait_for(lambda: "Can't follow anyone: The robot doesn't know anyone yet" in self.page(notice))
        self.rover.greeter.save("", "Ada", "Hi", b"photo")
        self.wait_for(lambda: self.rover._following)  # The pretend person is above the middle.
        self.wait_for(lambda: self.page("document.querySelector('#lift output').textContent").endswith("° up"))
        self.assertNotIn("Can't follow", self.page(notice))
        self.assertEqual(self.page(pressed), "true")
        self.assertEqual(self.page("document.getElementById('greet').getAttribute('aria-pressed')"), "false")

        self.press(LEFT)  # A person turning the camera wins.
        self.wait_for(lambda: self.rover._wanted_look[0] > 10)
        self.release(LEFT)
        time.sleep(0.3)
        look = self.rover._wanted_look
        time.sleep(1)
        self.assertEqual(self.rover._wanted_look, look)
        self.press(("KeyC", "c"))
        self.release(("KeyC", "c"))
        self.wait_for(lambda: self.rover._wanted_look == (0, 0))

        self.rover.greeter.follow(False)  # As if from another page.
        self.wait_for(lambda: self.page(pressed) == "false")
        self.assertEqual(self.wheels(), (0, 0))
        self.assertEqual(self.told, [])

    def test_release_on_the_pin_page(self):
        cookie, self.pin.cookie = self.pin.cookie, "changed"
        self.press(W)
        self.wait_for(lambda: self.page("!document.getElementById('lock').hidden"))
        self.release(W)
        self.pin.cookie = cookie
        time.sleep(0.4)
        self.assertFalse(self.is_going())
        self.assertEqual(self.wheels(), (0, 0))

    def test_show_it_on_the_robot(self):
        def says():
            return self.page("document.getElementById('pinStatus').textContent")

        self.addCleanup(self.browser, "size")
        self.rover.screen = types.SimpleNamespace(problem=None)
        self.pin.cookie = "changed"
        self.wait_for(lambda: self.page("!document.getElementById('lock').hidden"))
        self.browser("click", "#showPin")
        self.wait_for(lambda: says().startswith("Look at the robot's screen."))
        self.assertEqual(self.rover.expression()["text"], "PIN: " + self.pin.pin)
        self.assertNotIn(self.pin.pin, self.page("document.documentElement.outerHTML"))
        self.rover.screen.problem = "it broke"  # A screen can take a few seconds to fail.
        self.wait_for(lambda: says().startswith("The robot's screen isn't working."), 10)
        self.assertIn("python3 -m rover.pin", says())
        for size in ((320, 568), (568, 320)):  # All of the PIN page can be reached.
            with self.subTest(size=size):
                self.browser("size", *size)
                self.wait_for(lambda: self.page("[innerWidth, innerHeight]") == list(size))
                top = self.page("(() => { const lock = document.getElementById('lock'); lock.scrollTop = 0;"
                                " return lock.querySelector('h2').getBoundingClientRect().top; })()")
                self.assertGreaterEqual(top, 0)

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

    def test_go_that_arrives_after_the_stop_is_left_out(self):
        self.assertTrue(self.rover.drive(0, 1, 0.2, "ipad", 1, 1))
        self.assert_drives()
        self.assertTrue(self.rover.drive(0, 0, 0.2, "ipad", 3, 1))
        self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", 2, 1))
        self.assertEqual([going for _, going in self.told], [True, False])
        self.assert_stops()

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

    # --- Auto-stop button and safety message order --------------------------

    def test_auto_stop_button_states(self):
        def button():
            return self.page("""(() => {
                const b = document.getElementById("autoStop");
                const dot = getComputedStyle(b.querySelector("span") || b, "::before").backgroundColor;
                return {
                    pressed: b.getAttribute("aria-pressed"),
                    label: b.getAttribute("aria-label") || "",
                    text: b.textContent.trim(),
                    blind: b.classList.contains("blind"),
                    dot,
                };
            })()""")

        notice = "document.getElementById('notice').textContent"

        # Practice robot sees a cupboard at start, so the button turns green ("on").
        self.wait_for(lambda: button()["pressed"] == "true" and not button()["blind"]
                      and "on" in button()["text"].lower())
        on = button()
        self.assertIn("on", on["label"].lower())
        self.assertNotIn("can't see", on["label"].lower())
        self.assertEqual(on["dot"], "rgb(22, 163, 74)")

        # A sensor that has never seen anything shows "can't see" (not green).
        reading = [None]

        def read():
            if isinstance(reading[0], Exception):
                raise reading[0]
            return reading[0]

        self.rover.distance = Gauge("distance", read, every=0.05)
        self.wait_for(lambda: button()["blind"])
        blind = button()
        self.assertEqual(blind["pressed"], "true")
        self.assertIn("can't see", blind["text"].lower())
        self.assertIn("can't see", blind["label"].lower())
        self.assertNotEqual(blind["dot"], "rgb(22, 163, 74)")

        # Switching off and back on works in "can't see" and never turns green.
        self.browser("click", "#autoStop")
        self.wait_for(lambda: not self.rover.auto_stop and button()["pressed"] == "false")
        off = button()
        self.assertFalse(off["blind"])
        self.assertIn("off", off["text"].lower())
        self.assertIn("off", off["label"].lower())
        self.assertNotEqual(off["dot"], "rgb(22, 163, 74)")

        self.browser("click", "#autoStop")
        self.wait_for(lambda: self.rover.auto_stop and button()["pressed"] == "true")
        self.assertTrue(button()["blind"])
        self.assertNotEqual(button()["dot"], "rgb(22, 163, 74)")

        # Driving forward still works when the sensor hasn't seen anything.
        self.press(W)
        self.assert_drives()
        self.release(W)
        self.assert_stops()

        # Seeing something (such as a hand) turns it green, and a clear room keeps it green.
        reading[0] = 0.4
        self.wait_for(lambda: not button()["blind"])
        self.assertEqual(button()["dot"], "rgb(22, 163, 74)")
        self.assertIn("on", button()["text"].lower())
        reading[0] = None
        time.sleep(0.35)
        self.assertFalse(button()["blind"])
        self.assertEqual(button()["dot"], "rgb(22, 163, 74)")

        # A sensor fault turns it back to "can't see" and reports the fault; recovery turns it green.
        with self.assertLogs("rover", "ERROR"):
            reading[0] = OSError("loose wire")
            self.wait_for(lambda: button()["blind"] and "loose wire" in self.page(notice))
        self.assertNotEqual(button()["dot"], "rgb(22, 163, 74)")
        reading[0] = 0.5
        self.wait_for(lambda: not button()["blind"] and self.page(notice) == "Practice robot")

        # No sensor at all shows "can't see", keeps the switch working, and allows driving.
        self.rover.distance = None
        self.wait_for(lambda: button()["blind"])
        self.browser("click", "#autoStop")
        self.wait_for(lambda: not self.rover.auto_stop and button()["pressed"] == "false")
        self.browser("click", "#autoStop")
        self.wait_for(lambda: self.rover.auto_stop and button()["blind"])
        self.press(W)
        self.assert_drives()
        self.release(W)
        self.assert_stops()

    def test_safety_messages_come_first(self):
        notice = "document.getElementById('notice').textContent"

        # A lasting voice problem shows when nothing more urgent is wrong, and
        # doesn't overwrite short flash() messages.
        self.rover.voice.problem = "No voice installed"
        self.rover.greeter.problem = "No face models"
        self.wait_for(lambda: self.page(notice) == "No voice installed")

        self.rover.camera.waking = True
        self.wait_for(lambda: self.page(notice) == "Waking up the camera…")

        self.browser("click", "#autoStop")
        self.wait_for(lambda: "Auto-stop is off" in self.page(notice))
        time.sleep(0.4)  # Several /state polls while voice problem stays set.
        self.assertIn("Auto-stop is off", self.page(notice))
        self.browser("click", "#autoStop")
        self.wait_for(lambda: self.rover.auto_stop and "Auto-stop is on" in self.page(notice))

        # Low battery, sensor faults, Auto-stop blocking and wheel faults all beat
        # short messages, camera waking, camera faults, voice and faces.
        battery = [dict(percent=4, charging=False)]
        self.rover.battery = Gauge("battery", lambda: battery[0], every=0.05)
        self.wait_for(lambda: "battery is very low (4%)" in self.page(notice))

        # A camera fault never hides a low battery either.
        self.rover.camera.problem = "No USB camera"
        time.sleep(0.25)
        self.assertIn("battery is very low (4%)", self.page(notice))

        # A battery gauge fault also beats camera, voice and faces.
        with self.assertLogs("rover", "ERROR"):
            self.rover.battery = Gauge("battery", lambda: (_ for _ in ()).throw(OSError("battery I2C")), every=0.05)
            self.wait_for(lambda: "battery I2C" in self.page(notice))

        # Restore a 4% battery, then check Auto-stop blocking beats waking, sensor fault, battery, voice and faces.
        distance = [0.15]

        def read_distance():
            if isinstance(distance[0], Exception):
                raise distance[0]
            return distance[0]

        self.rover.battery = Gauge("battery", lambda: battery[0], every=0.05)
        self.wait_for(lambda: "battery is very low (4%)" in self.page(notice))

        self.rover.distance = Gauge("distance", read_distance, every=0.05)
        self.wait_for(lambda: self.rover.distance.level == 0.15)
        self.rover.camera.problem = None
        self.press(W)
        self.wait_for(lambda: self.page(notice).startswith("Auto-stop:"))
        with self.assertLogs("rover", "ERROR"):
            distance[0] = OSError("sensor dead")
            self.wait_for(lambda: "distance" in self.rover.state()["problems"])
            time.sleep(0.25)
            self.assertTrue(self.page(notice).startswith("Auto-stop:"))

        # Wheel fault beats Auto-stop blocking.
        with self.rover._lock:
            self.rover._move_failed = True
            self.rover._problems["drive"] = "motor board gone"
        self.wait_for(lambda: "The wheels aren't working" in self.page(notice))

        # Letting go clears Auto-stop; clearing drive fault reveals the sensor fault above battery/camera.
        self.release(W)
        with self.rover._lock:
            self.rover._move_failed = False
            self.rover._problems.pop("drive", None)
        self.rover.camera.problem = "No USB camera"
        self.wait_for(lambda: "sensor dead" in self.page(notice))

        # Clear higher warnings and check "The picture has frozen" beats voice and faces,
        # but never hides battery, sensor or Auto-stop warnings.
        self.rover.camera.problem = None
        self.rover.camera.waking = False
        distance[0] = 1.5
        battery[0] = {"percent": 80, "charging": False}

        real_frame = self.rover.camera.frame
        self.rover.camera.frame = lambda after, timeout=1.0: (time.sleep(0.1), None)[1]
        self.addCleanup(setattr, self.rover.camera, "frame", real_frame)
        self.wait_for(lambda: "The picture has frozen" in self.page(notice), seconds=4.0)

        battery[0] = {"percent": 4, "charging": False}
        self.wait_for(lambda: "battery is very low (4%)" in self.page(notice))
        battery[0] = {"percent": 80, "charging": False}
        self.wait_for(lambda: "The picture has frozen" in self.page(notice))

        distance[0] = 0.15
        self.wait_for(lambda: self.rover.distance.level == 0.15)
        self.press(W)
        self.wait_for(lambda: self.page(notice).startswith("Auto-stop:"))
        self.release(W)
        distance[0] = 1.5
        self.wait_for(lambda: "The picture has frozen" in self.page(notice))

        with self.assertLogs("rover", "ERROR"):
            distance[0] = OSError("bad echo")
            self.wait_for(lambda: "bad echo" in self.page(notice))

    # --- Sleeping -----------------------------------------------------------

    def shown(self, id):
        return self.page("document.getElementById({!r}).offsetParent !== null || "
                         "getComputedStyle(document.getElementById({!r})).display !== 'none'".format(id, id))

    def is_on_top(self, id):
        """Would a tap in the middle of it reach it?"""
        return self.page("""(() => {{
            const it = document.getElementById({!r}), box = it.getBoundingClientRect();
            return it.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
        }})()""".format(id))

    def is_asleep(self):
        return self.rover.state()["sleep"] == "asleep"

    def wake(self):
        self.wait_for(lambda: self.is_on_top("wake"))
        self.browser("click", "#wake")
        self.wait_for(lambda: self.rover.state()["sleep"] == "awake")
        self.wait_for(lambda: not self.shown("asleep"))

    def test_sleep_button_and_wake_up_button(self):
        self.page("""{
            const send = window.fetch;
            window.asked = [];
            window.fetch = (path, options) => { asked.push(path.split("?")[0]); return send(path, options); };
        }""")
        self.assertFalse(self.shown("asleep"))
        self.browser("click", "#sleep")
        self.wait_for(lambda: self.shown("asleep"))
        self.assertTrue(self.is_asleep())
        self.assertIn("76%", self.page("document.getElementById('asleepBattery').textContent"))
        for hidden in ("drive", "look", "text", "faces"):  # Dimmed, and out of reach.
            self.assertFalse(self.is_on_top(hidden), hidden)
        self.assertEqual(self.page("document.getElementById('notice').textContent"), "Practice robot")

        time.sleep(0.3)  # For a picture that was already on its way.
        self.page("asked.length = 0")
        look = self.rover._wanted_look
        self.press(W, LEFT, SPACE, ("Enter", "Enter"))  # Nothing but the button wakes it.
        time.sleep(2.2)
        self.release(W, LEFT, SPACE, ("Enter", "Enter"))
        asked = self.page("asked")
        self.assertEqual(set(asked), {"/state"})  # No pictures, and about once a second.
        self.assertTrue(1 <= len(asked) <= 4, asked)
        self.assertTrue(self.is_asleep())
        self.assertEqual((self.told, self.rover._wanted_look, self.wheels()), ([], look, (0, 0)))

        self.browser("click", "#asleepOff")  # Turning off is still possible.
        self.assertTrue(self.is_on_top("turnOff"))
        self.browser("click", "#keepOn")

        self.page("location.reload()")  # Loading the page again doesn't wake it.
        self.wait_for(lambda: self.page("document.readyState") == "complete" and self.shown("asleep"))
        self.assertTrue(self.is_asleep())

        self.wake()
        self.wait_for(lambda: self.page("!document.body.classList.contains('stale')"))
        self.assertEqual((self.told, self.wheels()), ([], (0, 0)))  # That press did nothing else.
        self.press(W)
        self.assert_drives()
        self.release(W)
        self.assert_stops()

    def test_a_quick_second_tap_on_wake_up_does_nothing_else(self):
        self.rover.distance = None  # So that waking up takes no time.
        self.rover.sleep()
        self.wait_for(lambda: self.is_on_top("wake"))
        self.browser("click", "#wake")
        woken = time.monotonic()
        self.wait_for(lambda: not self.is_asleep())
        while time.monotonic() - woken < 0.4:  # The page behind stays covered for a moment.
            self.assertFalse(self.is_on_top("picture"))
            self.assertFalse(self.is_on_top("drive"))
        self.wait_for(lambda: not self.shown("asleep"))
        self.assertTrue(self.is_on_top("drive"))
        self.assertEqual(self.told, [])

    def test_finger_and_key_held_through_a_sleep_must_press_again(self):
        def through_a_sleep(drives=True):
            if drives:
                self.assert_drives()
            self.rover.sleep()  # As if from another page.
            self.wait_for(lambda: self.shown("asleep"))
            self.wait_for(lambda: self.wheels() == (0, 0))
            self.rover.wake(self.rover.state()["sleep_number"])
            self.wait_for(lambda: not self.shown("asleep"))
            self.told.clear()

        self.browser("touch", "#drive", 0, 0.7)
        through_a_sleep()
        self.browser("slide", "#drive", 0, 0.9)
        self.assert_stops()
        self.assertEqual(self.told, [])
        self.browser("lift")
        self.browser("touch", "#drive", 0, 0.7)
        self.assert_drives()
        self.browser("lift")
        self.assert_stops()

        self.press(W)
        through_a_sleep()
        self.browser("press", *W, True)
        self.assert_stops()
        self.assertEqual(self.told, [])
        self.release(W)

        for name, begin, move, end in (
                ("key", lambda: self.press(LEFT), lambda: self.browser("press", *LEFT, True), lambda: self.release(LEFT)),
                ("swipe", lambda: self.browser("touch", "#picture"), lambda: self.browser("slide", "#picture", 0.5, 0.2),
                 lambda: self.browser("lift"))):
            with self.subTest("turning the camera", by=name):
                begin()
                through_a_sleep(drives=False)
                look = self.rover._wanted_look
                move()
                time.sleep(0.4)
                self.assertEqual(self.rover._wanted_look, look)
                end()

    def test_falls_asleep_by_itself_after_a_warning(self):
        with mock.patch("rover.robot.SLEEP_AFTER", 2.0), mock.patch("rover.robot.SLEEP_WARNING", 1.2):
            self.rover.touched()
            self.wait_for(lambda: self.shown("sleepy"))
            self.assertFalse(self.is_asleep())
            self.browser("click", "#map")  # Touching the page keeps it awake.
            self.wait_for(lambda: not self.shown("sleepy"), 0.8)
            self.wait_for(lambda: self.shown("sleepy"))
            self.assertIn("Going to sleep soon", self.page("document.getElementById('sleepy').textContent"))
            self.wait_for(lambda: self.shown("asleep"))
            self.assertFalse(self.shown("sleepy"))
            self.assertTrue(self.is_asleep())
        self.wake()

    def test_stays_awake_while_someone_is_using_the_page(self):
        def assert_awake(do=lambda: None):
            end = time.monotonic() + 2.4
            while time.monotonic() < end:
                do()
                time.sleep(0.2)
                self.assertFalse(self.is_asleep())

        with mock.patch("rover.robot.SLEEP_AFTER", 1.2), mock.patch("rover.robot.SLEEP_WARNING", 0.4):
            for name, begin, do, end in (
                    ("a finger anywhere", lambda: self.browser("touch", "#map"), lambda: None, lambda: self.browser("lift")),
                    ("a held key", lambda: self.press(W), lambda: None, lambda: self.release(W)),
                    ("a finger in the middle of the pad", lambda: self.browser("touch", "#drive"), lambda: None,
                     lambda: self.browser("lift")),
                    ("typing", lambda: self.browser("click", "#text"),
                     lambda: (self.press(("KeyA", "a")), self.release(("KeyA", "a"))), lambda: None),
                    ("choosing a photo", lambda: self.page(
                        "document.getElementById('photos').dispatchEvent(new Event('click'))"), lambda: None,
                     lambda: self.page("document.getElementById('photos').dispatchEvent(new Event('cancel'))"))):
                with self.subTest(name):
                    begin()
                    assert_awake(do)
                    end()
            self.wait_for(self.is_asleep, 3)  # Once nobody does, it does.
        self.wake()

    def test_stays_awake_while_a_person_is_being_added(self):
        learning = threading.Event()

        def slowly(engine, photo):
            learning.set()
            time.sleep(2.5)
            return [1.0], photo

        with mock.patch.object(simulator.PretendFaces, "learn", slowly), mock.patch("rover.robot.SLEEP_AFTER", 1.2):
            self.browser("click", "#faces")
            self.page("""(async () => {
                const canvas = document.createElement("canvas"), files = new DataTransfer();
                canvas.width = canvas.height = 20;
                files.items.add(new File([await new Promise(done => canvas.toBlob(done))], "ada.png", { type: "image/png" }));
                document.getElementById("photos").files = files.files;
                document.getElementById("name").value = "Ada";
                document.getElementById("save").click();
            })()""")
            self.assertTrue(learning.wait(3))
            while not self.rover.greeter.people():
                self.assertFalse(self.is_asleep())
                time.sleep(0.1)
            self.wait_for(lambda: self.shown("asleep"))  # The open panel doesn't keep it awake.
            self.assertTrue(self.is_on_top("wake"))
        self.wake()
        self.assertTrue(self.shown("panel"))  # And it is still there afterwards.

    # --- Which side driving is on -------------------------------------------

    def driving_side(self):
        """Where the driving and camera pads really are on the screen."""
        drive, look = self.page("""["drive", "look"].map(id => {
            const box = document.getElementById(id).getBoundingClientRect();
            return box.left + box.width / 2 < innerWidth / 2 ? "left" : "right";
        })""")
        self.assertNotEqual(drive, look)
        return drive

    def swap(self):
        before = self.driving_side()
        self.browser("click", "#swap")
        self.wait_for(lambda: self.driving_side() != before)
        time.sleep(0.7)  # The sections can't be pressed for a moment.

    def reload(self):
        self.page("window.old = true")
        self.page("location.reload()")
        self.wait_for(lambda: self.page("!window.old && document.readyState === 'complete'"))
        self.wait_for(lambda: self.page("document.getElementById('notice').textContent") == "Practice robot")

    def assert_everything_works(self):
        """Pads and keys do what they say, and right is right."""
        for name, begin, end in (("touch", lambda: self.browser("touch", "#drive", 0.7, 0), lambda: self.browser("lift")),
                                 ("keys", lambda: self.press(D), lambda: self.release(D))):
            with self.subTest("driving", by=name, side=self.driving_side()):
                look = self.rover._wanted_look
                begin()
                self.assert_drives()
                self.assertGreater(*self.wheels())  # The left wheel goes faster: it turns right.
                end()
                self.assert_stops()
                self.assertEqual(self.rover._wanted_look, look)
        for name, begin, end in (("touch", lambda: self.browser("touch", "#look", 0.7, 0), lambda: self.browser("lift")),
                                 ("keys", lambda: self.press(RIGHT), lambda: self.release(RIGHT))):
            with self.subTest("camera", by=name, side=self.driving_side()):
                self.told.clear()
                begin()
                self.wait_for(lambda: self.rover._wanted_look[0] < -10)  # Counted up to the left.
                end()
                self.wait_for(lambda: "right" in self.page("document.querySelector('#pan output').textContent"))
                scale = self.page("parseFloat(document.querySelector('#pan b').style.left)")
                self.assertGreater(scale, 50)
                time.sleep(0.2)
                self.browser("touch", "#look")  # The middle of the pad.
                self.browser("lift")
                self.wait_for(lambda: self.rover._wanted_look == (0, 0))
                self.assertEqual(self.told, [])

    def test_driving_is_on_the_right_until_sides_are_swapped(self):
        self.assertEqual(self.driving_side(), "right")
        self.assert_everything_works()
        self.swap()
        self.assertEqual(self.driving_side(), "left")
        self.assert_everything_works()

        # It is remembered, and the page never shows the wrong way round first.
        self.browser("runFirst", """
            window.sides = [];
            requestAnimationFrame(function look() {
                const pad = document.getElementById("drive");
                if (pad) sides.push(pad.getBoundingClientRect().left < innerWidth / 2);
                if (sides.length < 20) requestAnimationFrame(look);
            });""")
        self.addCleanup(self.browser, "runFirst")
        self.reload()
        self.assertEqual(self.driving_side(), "left")
        self.wait_for(lambda: self.page("sides.length") == 20)
        self.assertTrue(all(self.page("sides")))
        self.swap()
        self.reload()
        self.assertEqual(self.driving_side(), "right")

    def test_sides_work_where_storage_is_blocked(self):
        self.browser("runFirst", """window.wrong = [];
            addEventListener("error", event => wrong.push(event.message));
            Object.defineProperty(window, "localStorage", {
                get() { throw new DOMException("blocked", "SecurityError"); } });""")
        self.addCleanup(self.browser, "runFirst")
        self.reload()
        self.assertEqual(self.page("(() => { try { return !localStorage; } catch { return 'blocked'; } })()"), "blocked")
        self.assertEqual(self.driving_side(), "right")
        self.browser("click", "#speedometer")
        self.wait_for(lambda: self.page("document.getElementById('speedometer').innerText.split(/\\s+/)") == ["0.0", "mph"])
        self.swap()
        self.assertEqual(self.driving_side(), "left")
        self.assertEqual(self.page("wrong"), [])
        self.assert_everything_works()

    def test_swapping_stops_the_robot_until_a_new_press(self):
        self.page("""{
            const send = window.fetch;
            window.touched = null;
            window.fetch = (path, options) => {
                if (path.startsWith("/state")) touched = path.includes("touched=1");
                return send(path, options);
            };
        }""")
        for side in ("left", "right"):  # Where driving goes.
            with self.subTest("finger", to=side):
                self.browser("touch", "#drive", 0, 0.7)
                self.assert_drives()
                self.browser("tapWithAnotherFinger", "#swap")
                self.assert_stops()
                self.assertEqual(self.driving_side(), side)
                look = self.rover._wanted_look
                time.sleep(0.3)
                self.told.clear()
                for pad in ("#look", "#drive", "#look"):  # The finger is still down, and wanders.
                    self.browser("slide", pad, 0, 0.7)
                    self.browser("slide", pad, 0.7, 0)
                self.assert_stops()
                self.browser("lift")
                self.assertEqual((self.told, self.rover._wanted_look), ([], look))
                self.wait_for(lambda: self.page("touched") is False)  # Or it would never fall asleep.
                self.browser("touch", "#drive", 0, 0.7)
                self.assert_drives()
                self.browser("lift")
                self.assert_stops()

        for side in ("left", "right"):
            with self.subTest("key", to=side):
                self.press(W)
                self.assert_drives()
                self.browser("click", "#swap")
                self.assert_stops()
                self.assertEqual(self.driving_side(), side)
                self.told.clear()
                self.browser("press", *W, True)
                self.assert_stops()
                self.release(W)
                self.assertEqual(self.told, [])
                self.press(W)
                self.assert_drives()
                self.release(W)
                self.assert_stops()

        for name, begin, move, end in (
                ("pad", lambda: self.browser("touch", "#look", 0.7, 0), lambda: self.browser("slide", "#look", 0.8, 0),
                 lambda: self.browser("lift")),
                ("swipe", lambda: self.browser("touch", "#picture", 0, -0.2), lambda: self.browser("slide", "#picture", 0.5, 0.2),
                 lambda: self.browser("lift")),
                ("key", lambda: self.press(RIGHT), lambda: self.browser("press", *RIGHT, True), lambda: self.release(RIGHT))):
            with self.subTest("turning the camera", by=name):
                begin()
                self.browser("click", "#swap")
                time.sleep(0.7)
                look = self.rover._wanted_look
                move()
                time.sleep(0.3)
                self.assertEqual(self.rover._wanted_look, look)
                end()

    def test_a_quick_second_tap_on_swap_sides_does_nothing_else(self):
        at = self.page("""(() => {
            const box = document.getElementById("swap").getBoundingClientRect();
            return [box.left + box.width / 2, box.top + box.height / 2];
        })()""")
        self.browser("click", "#swap")
        self.assertFalse(self.page("Boolean(document.elementFromPoint({}, {}).closest('.grip'))".format(*at)))
        time.sleep(0.7)
        self.assertTrue(self.page("Boolean(document.elementFromPoint({}, {}).closest('.drive'))".format(*at)))
        self.assertEqual(self.driving_side(), "left")

    def test_tab_follows_the_screen(self):
        driving, camera = ["speedometer", "speed", "showLines", "openAdjust", "autoStop"], ["swap", "reset"]
        for order in (camera + driving, driving + camera):
            self.page("document.getElementById('shoot').focus()")
            seen = []
            for _ in order:
                self.press(TAB)
                self.release(TAB)
                seen.append(self.page("document.activeElement.name || document.activeElement.id"))
            self.assertEqual(seen, order)
            self.swap()
            self.assertEqual(self.page("document.activeElement.id"), "swap")

    # Screens to try. The pads and the picture were this wide before the sections had headings.
    SIZES = {(320, 568): (160, 211), (568, 320): (140, 240), (390, 664): (160, 339), (390, 844): (160, 390),
             (844, 390): (140, 435), (820, 1180): (210, 816), (1180, 820): (210, 712), (1280, 800): (210, 812)}

    def set_size(self, size):
        self.browser("size", *size)
        self.wait_for(lambda: self.page("[innerWidth, innerHeight]") == list(size))

    def test_both_layouts_fit_every_screen(self):
        self.addCleanup(self.browser, "size")
        usual = self.page("[innerWidth, innerHeight]")
        for side in ("right", "left"):
            self.assertEqual(self.driving_side(), side)
            for size, (pad, picture) in self.SIZES.items():
                with self.subTest(size=size, driving=side):
                    self.set_size(size)
                    self.assertEqual(self.driving_side(), side)
                    seen = self.page("""(() => {
                        const box = at => {
                            const { left, top, right, bottom } = document.querySelector(at).getBoundingClientRect();
                            return [left, top, right, bottom];
                        };
                        const view = document.querySelector(".view").getBoundingClientRect();
                        return {
                            grips: ["#driving", "#speedometer", ".speed", "#showLines", "#openAdjust", "#autoStop", "#drive"].map(box),
                            camera: ["#turning", "#swap", ".map", "#look"].map(box),
                            lift: box("#lift"), shoot: box("#shoot"), view: box(".view"),
                            picture: Math.min(view.width, view.height * 4 / 3),
                        };
                    })()""")
                    for group in ("grips", "camera"):
                        for i, one in enumerate(seen[group]):
                            self.assertTrue(one[0] >= 0 and one[1] >= 0 and one[2] <= size[0] and one[3] <= size[1], one)
                            for other in seen[group][i + 1:]:
                                self.assertFalse(self.overlap(one, other), (one, other))
                        self.assertAlmostEqual(seen[group][-1][2] - seen[group][-1][0], pad, delta=1)
                        self.assertFalse(self.overlap(seen[group][0], seen["view"]))
                    self.assertGreaterEqual(seen["picture"], picture - 1)
                    self.assertFalse(self.overlap(seen["lift"], seen["shoot"]))
                    middle = (seen["view"][0] + seen["view"][2]) / 2
                    camera_first = seen["camera"][-1][0] < seen["grips"][-1][0]
                    self.assertEqual(seen["lift"][0] < middle, camera_first)  # The scale is on the camera's side,
                    self.assertEqual(seen["shoot"][0] > middle, camera_first)  # and the photo button on the other.
            if side == "right":
                self.browser("size")
                # Until the page is back to its usual size, the click could miss the button.
                self.wait_for(lambda: self.page("[innerWidth, innerHeight]") == usual)
                self.swap()

    def test_speed_label_can_be_seen_on_every_screen(self):
        self.addCleanup(self.browser, "size")
        usual = self.page("[innerWidth, innerHeight]")
        for side in ("right", "left"):
            self.assertEqual(self.driving_side(), side)
            for size in self.SIZES:
                with self.subTest(size=size, driving=side):
                    self.set_size(size)
                    seen = self.page("""(() => {
                        const edges = ({ left, top, right, bottom }) => [left, top, right, bottom];
                        const box = at => edges(document.querySelector(at).getBoundingClientRect());
                        const legend = document.querySelector(".speed legend"), style = getComputedStyle(legend);
                        const range = document.createRange();
                        range.selectNodeContents(legend);
                        const word = edges(range.getBoundingClientRect()), middle = (word[1] + word[3]) / 2;
                        const at = x => document.elementFromPoint(x, middle);
                        const under = at(word[0] + 1).value;  // What a tap on the word chooses.
                        legend.style.pointerEvents = "auto";  // Or it is never found at a place on the screen.
                        const uncovered = [word[0] + 1, (word[0] + word[2]) / 2, word[2] - 1].every(x => at(x) === legend);
                        legend.style.pointerEvents = "";
                        return {
                            text: legend.innerText, font: parseFloat(style.fontSize), under, uncovered,
                            shown: [style.visibility, style.opacity, style.clipPath], word,
                            legend: box(".speed legend"), control: box(".speed"),
                            others: ["#driving", "#speedometer", "#showLines", "#openAdjust", "#autoStop", "#drive", ".view"].map(box)
                                .concat([...document.querySelectorAll(".speed span")].map(one => edges(one.getBoundingClientRect()))),
                            // How much of each choice can be pressed, and whether its top and bottom edges really work.
                            targets: [...document.querySelectorAll(".speed input")].map(one => {
                                const { left, top, width, height } = one.getBoundingClientRect(), x = left + width / 2;
                                return [width, height, [top + 1, top + height - 1].every(y => document.elementFromPoint(x, y) === one)];
                            }),
                        };
                    })()""")
                    self.assertEqual(seen["text"], "Speed")
                    self.assertEqual(seen["shown"], ["visible", "1", "none"])
                    self.assertGreaterEqual(seen["font"], 11)
                    self.assertTrue(seen["uncovered"])
                    self.assertEqual(seen["under"], "0.2")  # Never a faster one.
                    legend, word, control = seen["legend"], seen["word"], seen["control"]
                    self.assertTrue(legend[0] <= word[0] and word[2] <= legend[2], (word, legend))
                    self.assertTrue(control[0] < legend[0] and control[1] < legend[1]
                                    and legend[2] < control[2] and legend[3] < control[3], (legend, control))
                    self.assertTrue(control[0] >= 0 and control[1] >= 0 and control[2] <= size[0] and control[3] <= size[1], control)
                    for other in seen["others"]:
                        self.assertFalse(self.overlap(legend, other), (legend, other))
                    width, height = size
                    tall = 36 if width > height and height <= 345 else 40 if width < height <= 725 else 44
                    for across, high, works in seen["targets"]:
                        self.assertGreaterEqual(across, (control[2] - control[0]) / 3 - 0.1)
                        self.assertGreaterEqual(high, tall)
                        self.assertTrue(works)
            if side == "right":
                self.browser("size")
                self.wait_for(lambda: self.page("[innerWidth, innerHeight]") == usual)
                self.swap()

    def slope(self):
        """How much of the slope in the Speed box is filled in, from 0 to 1, as it looks on the screen."""
        left, top, width, height = self.page("""(() => {
            const legend = document.querySelector(".speed legend"), box = legend.getBoundingClientRect();
            const { width, height } = getComputedStyle(legend, "::after");
            return [box.right - parseFloat(width), (box.top + box.bottom - parseFloat(height)) / 2, parseFloat(width), parseFloat(height)];
        })()""")
        self.assertGreater(width, 50)
        self.assertGreaterEqual(height, 8)
        picture = self.browser("photograph", left, top, width, height, 4)
        # Along the foot of the slope: is each dot the ink, the box's own sand colour, or something between?
        dots = self.page("""(async () => {
            const image = new Image();
            image.src = "data:image/png;base64,%s";
            await image.decode();
            const canvas = document.createElement("canvas");
            canvas.width = image.width;
            canvas.height = image.height;
            const pen = canvas.getContext("2d");
            pen.drawImage(image, 0, 0);
            const row = pen.getImageData(0, Math.floor(image.height * 0.93), image.width, 1).data;
            const near = (at, colour) => colour.every((part, i) => Math.abs(row[at + i] - part) < 30);
            return Array.from({ length: image.width }, (_, x) =>
                near(x * 4, [0x17, 0x18, 0x1c]) ? "#" : near(x * 4, [0xe8, 0xdc, 0xc4]) ? " " : "-").join("");
        })()""" % picture)
        filled = dots.rfind("#") + 1
        start = len(dots) // 8  # Before this, it is too thin to tell, and the last dots can fall outside it.
        # Filled from the slow end, then faint but there, up to the top.
        self.assertRegex(dots[start:-2], "^#*-*$")
        return filled / len(dots)

    def assert_slope(self, part):
        self.wait_for(lambda: abs(self.slope() - part) < 0.015, message="the slope isn't filled to {:.2f}".format(part))

    PARTS = (("0.2", 1 / 3), ("0.35", 2 / 3), ("0.6", 1))

    def test_slope_fills_up_to_the_chosen_speed(self):
        chosen = "document.querySelector('[name=speed]:checked').value"
        self.assert_slope(1 / 3)  # As soon as the page opens.
        for way in ("click", "touch"):
            for value, part in self.PARTS[1:] + self.PARTS[:1]:
                with self.subTest(way, speed=value):
                    self.browser(way, "[name=speed][value='{}']".format(value))
                    if way == "touch":
                        self.browser("lift")
                    self.wait_for(lambda: self.page(chosen) == value)
                    self.assert_slope(part)
        self.page("document.getElementById('speedometer').focus()")
        self.press(TAB)
        self.release(TAB)
        for key, (value, part) in zip((RIGHT, RIGHT, LEFT, LEFT), self.PARTS[1:] + self.PARTS[1::-1]):
            with self.subTest("keyboard", speed=value):
                self.press(key)
                self.release(key)
                self.assertEqual(self.page(chosen), value)
                self.assert_slope(part)
        self.assertEqual(self.told, [])  # It is only a picture: nothing moved.

    def test_slope_is_right_on_every_screen(self):
        self.addCleanup(self.browser, "size")
        for size in (*self.SIZES, (568, 340)):  # The last is for the shortest screens.
            self.set_size(size)
            for value, part in self.PARTS:
                with self.subTest(size=size, speed=value):
                    self.browser("click", "[name=speed][value='{}']".format(value))
                    self.assert_slope(part)

    def test_slope_changes_at_once_for_people_who_want_less_motion(self):
        moving = "document.querySelector('.speed').getAnimations({ subtree: true }).length"
        choose = "document.querySelector(\"[name=speed][value='%s']\").click(), " + moving
        self.assertEqual(self.page(choose % "0.6"), 1)
        self.addCleanup(self.browser, "lessMotion", False)
        self.browser("lessMotion", True)
        self.assertEqual(self.page(choose % "0.2"), 0)
        self.assert_slope(1 / 3)

    def test_slope_shows_no_speed_in_a_browser_without_has(self):
        self.page("""(() => {
            const { cssRules } = document.styleSheets[0], sheet = document.styleSheets[0];
            for (let i = cssRules.length; i--;) if (cssRules[i].selectorText?.includes(":has(")) sheet.deleteRule(i);
        })()""")
        for value, _ in self.PARTS:
            with self.subTest(speed=value):
                self.browser("click", "[name=speed][value='{}']".format(value))
                self.assert_slope(0)

    def test_focus_outline_goes_round_the_whole_speed_box(self):
        outline = """(() => {
            const style = getComputedStyle(document.querySelector("[name=speed]:checked + span"), "::before");
            return [style.outlineStyle, style.outlineWidth, style.width === getComputedStyle(document.querySelector(".speed")).width];
        })()"""
        self.browser("click", "[name=speed][value='0.35']")
        self.assertNotEqual(self.page(outline)[0], "solid")
        self.page("document.getElementById('speedometer').focus()")
        self.press(TAB)
        self.release(TAB)
        self.assertEqual(self.page("document.activeElement.value"), "0.35")
        self.assertEqual(self.page(outline), ["solid", "3px", True])

    @staticmethod
    def overlap(a, b):
        return a[0] < b[2] - 0.5 and b[0] < a[2] - 0.5 and a[1] < b[3] - 0.5 and b[1] < a[3] - 0.5

    # --- Which keys drive ---------------------------------------------------

    LETTERS, ARROWS = (W, S, A, D), (UP, DOWN, LEFT, RIGHT)

    def laptop(self):
        """Without a touchscreen. With only a touchscreen, there is no Keys button."""
        self.browser("touchscreen", False)
        self.addCleanup(self.browser, "touchscreen", True)
        self.wait_for(lambda: self.shown("openKeys"))

    def choose(self, arrangement):
        self.browser("click", "#openKeys")
        self.wait_for(lambda: self.is_on_top("keysDone"))
        self.browser("click", "[name=arrangement][value={}]".format(arrangement))
        self.assertEqual(self.page("document.querySelector('[name=arrangement]:checked').value"), arrangement)
        self.browser("click", "#keysDone")
        self.wait_for(lambda: not self.shown("keys"))

    def assert_camera_still(self):
        time.sleep(0.15)  # For anything that was already on its way.
        look = self.rover._wanted_look
        time.sleep(0.3)
        self.assertEqual(self.rover._wanted_look, look)

    def assert_key_drives(self, key, way):
        look, sign = self.rover._wanted_look, lambda speed: (speed > 0) - (speed < 0)
        ways = {"up": (1, 1), "down": (-1, -1), "left": (-1, 1), "right": (1, -1)}
        self.press(key)
        self.assert_drives()
        self.wait_for(lambda: tuple(map(sign, self.wheels())) == ways[way], message="{} isn't {}".format(key, way))
        self.release(key)
        self.assert_stops(0.2)
        self.assertEqual(self.rover._wanted_look, look)

    def assert_key_looks(self, key, way):
        self.press(("KeyC", "c"))
        self.release(("KeyC", "c"))
        self.wait_for(lambda: self.rover._wanted_look == (0, 0))
        told = len(self.told)
        self.press(key)
        across, up = {"up": (0, 1), "down": (0, -1), "left": (1, 0), "right": (-1, 0)}[way]  # Left counts up.
        self.wait_for(lambda: self.rover._wanted_look[0] * across + self.rover._wanted_look[1] * up > 8,
                      message="{} doesn't look {}".format(key, way))
        self.release(key)
        self.assert_camera_still()
        self.assertEqual(bool(self.rover._wanted_look[0]), bool(across))
        self.assertEqual(bool(self.rover._wanted_look[1]), bool(up))
        self.assertEqual(len(self.told), told)

    def assert_arrangement(self, arrangement):
        """Every key does what it should, and the page says so."""
        driving, looking = (self.LETTERS, self.ARROWS) if arrangement == "letters" else (self.ARROWS, self.LETTERS)
        for keys, check in ((driving, self.assert_key_drives), (looking, self.assert_key_looks)):
            for key, way in [*zip(keys, ("up", "down", "left", "right")), *([(E, "up")] if W in keys else [])]:
                with self.subTest(arrangement, key=key[0]):
                    check(key, way)
        letters, arrows = [["W", "E"], ["S"], ["A"], ["D"]], [["↑"], ["↓"], ["←"], ["→"]]
        drives, looks = (letters, arrows) if arrangement == "letters" else (arrows, letters)
        listed = """[...document.querySelectorAll('#{} dd')].map(at => [...at.querySelectorAll('kbd')].map(key => key.textContent))"""
        self.assertEqual(self.page(listed.format("driveKeys")), drives)
        self.assertEqual(self.page(listed.format("lookKeys")), looks + [["C"]])
        for pad, by_letters in (("drive", arrangement == "letters"), ("look", arrangement == "arrows")):
            label = self.page("document.getElementById('{}').getAttribute('aria-label')".format(pad))
            self.assertIn("W or E, A, S and D" if by_letters else "the arrow keys", label)
            self.assertNotIn("the arrow keys" if by_letters else "W or E", label)

    def test_both_arrangements_and_the_choice_is_remembered(self):
        self.assert_arrangement("letters")  # Until someone chooses.
        self.laptop()
        self.choose("arrows")
        self.assert_arrangement("arrows")
        self.reload()
        self.assertEqual(self.page("document.querySelector('[name=arrangement]:checked').value"), "arrows")
        self.assert_arrangement("arrows")
        self.choose("letters")
        self.reload()
        self.assert_arrangement("letters")

    def test_keys_work_where_storage_is_blocked(self):
        self.browser("runFirst", """window.wrong = [];
            addEventListener("error", event => wrong.push(event.message));
            Object.defineProperty(window, "localStorage", {
                get() { throw new DOMException("blocked", "SecurityError"); } });""")
        self.addCleanup(self.browser, "runFirst")
        self.reload()
        self.laptop()
        self.assert_key_drives(W, "up")
        self.choose("arrows")
        self.assert_key_drives(UP, "up")
        self.assert_key_looks(W, "up")
        self.assertEqual(self.page("wrong"), [])

    def test_e_and_w_together_carry_on_until_both_are_up(self):
        for first, last in ((W, E), (E, W)):
            with self.subTest("driving", last=last[1]):
                self.press(first)
                self.assert_drives()
                self.press(last)
                self.release(first)
                self.told.clear()
                time.sleep(DRIVE_TIMEOUT + 0.2)
                self.assertTrue(self.told and all(going for _, going in self.told))
                self.assert_drives()
                self.release(last)
                self.assert_stops()
        self.laptop()
        self.choose("arrows")
        self.told.clear()
        for first, last in ((W, E), (E, W)):
            with self.subTest("camera", last=last[1]):
                self.press(("KeyC", "c"))
                self.release(("KeyC", "c"))
                self.wait_for(lambda: self.rover._wanted_look == (0, 0))
                self.press(first, last)
                self.release(first)
                look = self.rover._wanted_look
                self.wait_for(lambda: self.rover._wanted_look[1] > look[1] + 8, message="the camera stopped")
                self.release(last)
                self.assert_camera_still()
        self.assertEqual(self.told, [])

    def test_e_on_other_keyboards(self):
        for key in (("KeyE", "у"), ("KeyD", "e")):  # Russian, and Dvorak, which has E where D is on others.
            with self.subTest(key):
                self.assert_key_drives(key, "up")

    def test_opening_the_keys_panel_stops_the_robot_until_a_new_press(self):
        self.laptop()
        for arrangement, key, camera_key in (("letters", W, UP), ("arrows", UP, W)):
            with self.subTest(arrangement):
                self.choose(arrangement)
                self.press(key)
                self.assert_drives()
                self.browser("click", "#openKeys")
                self.assert_stops()
                self.browser("press", *key, True)  # Still held.
                self.assert_stops()
                self.release(key)
                self.told.clear()
                look = self.rover._wanted_look
                for other in (*self.LETTERS, *self.ARROWS, E):  # Nothing moves while it is open.
                    self.press(other)
                    self.release(other)
                self.assert_stops()
                self.assertEqual((self.told, self.rover._wanted_look), ([], look))
                self.assertEqual(self.page("document.querySelector('[name=arrangement]:checked').value"), arrangement)
                self.browser("click", "#keysDone")
                self.assert_key_drives(key, "up")

                self.press(camera_key)
                self.wait_for(lambda: self.rover._wanted_look != look)
                self.browser("click", "#openKeys")
                self.assert_camera_still()
                self.browser("press", *camera_key, True)
                self.assert_camera_still()
                self.release(camera_key)
                self.browser("click", "#keysDone")

    def test_escape_stops_the_robot_with_the_keys_panel_open(self):
        self.laptop()
        self.browser("click", "#openKeys")
        self.page("""{
            const send = window.fetch;
            window.stops = 0;
            window.fetch = (path, options) => {
                if (path === "/drive") { const { x, y } = JSON.parse(options.body); if (!x && !y) stops++; }
                return send(path, options);
            };
            // Nothing can move while it is open, so set the robot off from behind it.
            const at = document.getElementById("drive"), box = at.getBoundingClientRect();
            at.setPointerCapture = () => {};
            at.dispatchEvent(new PointerEvent("pointerdown", {
                pointerId: 9, clientX: box.left + box.width / 2, clientY: box.top + 10, bubbles: true }));
        }""")
        self.assert_drives()
        self.press(ESCAPE)
        self.release(ESCAPE)
        self.assert_stops()
        self.assertGreater(self.page("stops"), 0)

    def test_changing_the_keys_while_one_is_held_needs_a_new_press(self):
        self.laptop()
        for before, after, key in (("letters", "arrows", W), ("arrows", "letters", UP),
                                   ("letters", "arrows", UP), ("arrows", "letters", W)):
            with self.subTest(before, key=key[1]):
                self.choose(before)
                look = self.rover._wanted_look
                self.press(key)
                self.wait_for(lambda: self.is_going() or self.rover._wanted_look != look)
                self.choose(after)
                self.assert_stops()
                self.assert_camera_still()
                self.told.clear()
                look = self.rover._wanted_look
                self.browser("press", *key, True)  # It mustn't start the other pad either.
                self.assert_stops()
                self.release(key)
                self.assertEqual((self.told, self.rover._wanted_look), ([], look))
                self.press(key)
                self.wait_for(lambda: self.is_going() or self.rover._wanted_look != look)
                self.release(key)
                self.assert_stops()
                self.assert_camera_still()

    def test_changing_the_keys_itself_stops_the_robot(self):
        """Even if something is moving while the panel is open."""
        self.press(W)
        self.assert_drives()
        self.page("document.querySelector('[name=arrangement][value=arrows]').click()")
        self.assert_stops()
        self.browser("press", *W, True)
        self.assert_stops()
        self.assert_camera_still()
        self.release(W)

    def test_arrows_drive_after_a_speed_is_clicked_but_not_after_tab(self):
        speed = "document.querySelector('[name=speed]:checked').value"
        self.laptop()
        self.choose("arrows")
        for value in ("0.6", "0.35"):
            with self.subTest("clicked", speed=value):
                self.browser("click", "[name=speed][value='{}']".format(value))
                for key, way in zip(self.ARROWS, ("up", "down", "left", "right")):
                    self.assert_key_drives(key, way)
                    self.assertEqual(self.page(speed), value)
        with self.subTest("clicked while driving"):
            self.press(UP)
            self.assert_drives()
            self.browser("click", "[name=speed][value='0.6']")
            self.browser("press", *UP, True)
            self.assert_drives()
            self.assertEqual(self.page(speed), "0.6")
            self.release(UP)
            self.assert_stops()

        with self.subTest("reached with Tab"):
            self.page("document.getElementById('speedometer').focus()")
            self.press(TAB)
            self.release(TAB)
            self.assertEqual(self.page("document.activeElement.name"), "speed")
            self.told.clear()
            self.press(LEFT)
            self.release(LEFT)
            self.assertEqual(self.page(speed), "0.35")
            self.press(LEFT)
            self.release(LEFT)
            self.assertEqual(self.page(speed), "0.2")
            self.assert_stops()
            self.assertEqual(self.told, [])
        with self.subTest("Tab while driving"):
            self.page("document.getElementById('speedometer').focus()")
            self.press(RIGHT)
            self.assert_drives()
            self.press(TAB)
            self.release(TAB)
            self.browser("press", *RIGHT, True)
            self.assert_drives()
            self.assertEqual(self.page(speed), "0.2")
            self.release(RIGHT)
            self.assert_stops()
        with self.subTest("then clicked after all"):
            self.browser("click", "[name=speed][value='0.2']")
            self.assert_key_drives(UP, "up")
            self.assertEqual(self.page(speed), "0.2")

        self.browser("touchscreen", True)
        with self.subTest("tapped"):
            self.browser("touch", "[name=speed][value='0.6']")
            self.browser("lift")
            self.wait_for(lambda: self.page(speed) == "0.6")
            self.assert_key_drives(LEFT, "left")
            self.assertEqual(self.page(speed), "0.6")

    def test_arrows_in_the_keys_panel(self):
        chosen = "document.querySelector('[name=arrangement]:checked').value"
        self.laptop()
        self.browser("click", "#openKeys")
        self.browser("click", "[name=arrangement][value=arrows]")
        self.press(UP)  # Trying it out mustn't change it back.
        self.release(UP)
        self.assertEqual(self.page(chosen), "arrows")
        self.page("document.getElementById('keysDone').focus()")
        self.press(TAB)
        self.release(TAB)
        self.press(UP)
        self.release(UP)
        self.assertEqual(self.page(chosen), "letters")
        self.press(DOWN)
        self.release(DOWN)
        self.assertEqual(self.page(chosen), "arrows")
        self.assert_stops()
        self.assertEqual(self.told, [])
        self.browser("click", "#keysDone")
        self.assert_key_drives(UP, "up")

    def test_arrows_do_not_drive_from_a_box_or_a_slider(self):
        self.laptop()
        self.choose("arrows")
        self.browser("click", "#openAdjust")
        for box in ("#text", "#height"):
            with self.subTest(box):
                self.browser("click", box)
                self.told.clear()
                for key in self.ARROWS:
                    self.press(key)
                    self.release(key)
                self.assert_stops()
                self.assertEqual(self.told, [])
        self.browser("click", "#showLines")
        self.press(DOWN)
        self.assert_drives()
        self.browser("click", "#height")
        self.assert_stops()
        self.release(DOWN)
        self.assertEqual(self.page("[scrollX, scrollY]"), [0, 0])

    def test_swap_sides_leaves_the_keys_alone(self):
        self.laptop()
        for arrangement in ("letters", "arrows"):
            self.choose(arrangement)
            for _ in range(2):
                self.swap()
                with self.subTest(arrangement, side=self.driving_side()):
                    drives, looks = (W, UP) if arrangement == "letters" else (UP, W)
                    self.assert_key_drives(drives, "up")
                    self.assert_key_looks(looks, "up")
                    self.assertEqual(self.page("document.querySelector('[name=arrangement]:checked').value"), arrangement)

    def test_keys_button_only_shows_where_there_may_be_a_keyboard(self):
        self.assertFalse(self.shown("openKeys"))  # Only a touchscreen.
        self.laptop()
        self.addCleanup(self.browser, "size")
        for size in ((1280, 800), (1000, 640), (390, 844), (568, 320)):
            with self.subTest(size=size):
                self.browser("size", *size)
                self.wait_for(lambda: self.page("[innerWidth, innerHeight]") == list(size))
                boxes = self.page("""[...document.querySelectorAll(".tools button")].map(button => {
                    const { left, top, right, bottom } = button.getBoundingClientRect();
                    return [left, top, right, bottom];
                })""")
                for i, one in enumerate(boxes):
                    self.assertTrue(one[0] >= 0 and one[2] <= size[0], one)
                    self.assertTrue(all(not self.overlap(one, other) for other in boxes[i + 1:]))
                self.browser("click", "#openKeys")
                self.wait_for(lambda: self.is_on_top("keysDone"))
                self.assertTrue(self.page("(at => at.scrollWidth <= at.clientWidth)(document.getElementById('keys'))"))
                self.browser("click", "#keysDone")

    # --- Outlines round faces ------------------------------------------------

    # Where the pretend person's face is in the picture, and the outline round it, in pixels on the
    # screen; and how much of the outline is white, and how much is the colour of the marks.
    OUTLINE = """(() => {
        const find = (id, counts) => {
            const canvas = document.getElementById(id), { width, height } = canvas, box = canvas.getBoundingClientRect();
            const scale = Math.min(box.width / width, box.height / height);
            const { data } = canvas.getContext("2d").getImageData(0, 0, width, height);
            let left = width, right = -1, top = height, bottom = -1, count = 0;
            for (let i = 0, at = 0; i < data.length; i += 4, at++) {
                if (!counts(data[i], data[i + 1], data[i + 2], data[i + 3])) continue;
                const x = at % width, y = (at - x) / width;
                left = Math.min(left, x); right = Math.max(right, x + 1); top = Math.min(top, y); bottom = Math.max(bottom, y + 1);
                count++;
            }
            if (!count) return null;
            const across = box.left + box.width / 2, down = box.top + box.height / 2;
            return { x: across + ((left + right) / 2 - width / 2) * scale, y: down + ((top + bottom) / 2 - height / 2) * scale,
                     w: (right - left) * scale, h: (bottom - top) * scale, count };
        };
        const near = (...want) => (...got) => got[3] > 250 && want.every((n, i) => Math.abs(n - got[i]) < 3); // Not blended edges.
        return { face: find("picture", near(0xf2, 0xc9, 0xa1)), white: find("lines", near(255, 255, 255)),
                 marks: find("lines", near(0x6c, 0xc8, 0xff)), boxes: faceBoxes() };
    })()"""

    def wait_for_mount(self):
        """It nods when it starts, and a face or a ball leaves the picture for a moment."""
        self.wait_for(lambda: self.rover._applied_look is not None and self.rover._settle_at is None
                      and self.rover._pan_tilt.tilt_servo.angle == 0)

    def add_person(self, *degrees):
        """Someone who stands still, that many degrees to the left. Gives a list to change where."""
        self.wait_for_mount()
        self.rover.distance = None  # So that nothing but the path lines is drawn as well as outlines.
        self.page("document.getElementById('showLines').click()")
        self.wait_for(lambda: self.page(self.OUTLINE)["white"] is None)  # Drawn again, without "1 m".
        self.rover.greeter.save("", "Ada", "Hi", b"photo")
        there = list(degrees)
        self.rover.camera.person.place = lambda: there and (
            1.4 * math.cos(math.radians(there[0])), 1.4 * math.sin(math.radians(there[0]))) or None
        return there

    def has_outline(self):
        return bool(self.page("faceBoxes().length"))

    def assert_lined_up(self):
        seen = self.page(self.OUTLINE)
        face, outline = seen["face"], seen["white"]
        self.assertTrue(face and outline, seen)
        self.assertLess(math.dist((face["x"], face["y"]), (outline["x"], outline["y"])), face["w"] * 0.12, seen)
        self.assertAlmostEqual(outline["w"], face["w"] * 0.9, delta=face["w"] * 0.15)  # The practice robot's boxes are 0.9 as wide.
        self.assertAlmostEqual(outline["h"], face["h"] * 0.9, delta=face["h"] * 0.15)
        return seen

    def test_outline_is_round_the_face_on_every_screen(self):
        self.addCleanup(self.browser, "size")
        self.add_person(15)
        self.assertFalse(self.has_outline())  # Nobody asked for one.
        self.assertIsNone(self.page(self.OUTLINE)["white"])
        self.rover.greeter.watch(True)
        self.wait_for(self.has_outline)
        for size in self.SIZES:
            with self.subTest(size=size):
                self.set_size(size)
                time.sleep(0.15)  # For it to be drawn again.
                self.assertIsNone(self.assert_lined_up()["marks"])  # Nobody is being followed.
        self.browser("size")
        self.page("document.getElementById('showLines').click()")  # With the path lines as well.
        time.sleep(0.1)
        self.assertTrue(self.has_outline())

    def test_whos_there_outlines_a_stranger_for_a_moment(self):
        self.add_person(-10)
        find = self.rover.greeter._make_engine
        self.rover.greeter._engine = None

        def stranger():
            engine = find()
            engine._print = [0.0] * 128
            return engine

        self.rover.greeter._make_engine = stranger
        self.browser("click", "#who")
        self.wait_for(self.has_outline)
        time.sleep(0.1)
        self.assertIsNone(self.assert_lined_up()["marks"])
        self.assertIn("I don't know this person", self.page("document.getElementById('notice').textContent"))
        time.sleep(1.2)
        self.assertTrue(self.has_outline())
        self.wait_for(lambda: not self.has_outline(), 1.5)

    def test_the_face_being_followed_has_marks_and_others_do_not(self):
        self.add_person(0)
        faces = self.rover.camera.faces
        self.rover.greeter._picture = lambda: [
            box for x, y, w, h in faces() for box in ((x, y, w, h), (x - 0.3, y, w, h), (x + 0.3, y, w, h))]
        self.browser("click", "#followFace")
        self.wait_for(lambda: self.page("faceBoxes().length") == 3)
        self.wait_for(lambda: self.rover._following)
        time.sleep(1)
        self.assertEqual(self.page("faceBoxes().map(box => box.followed)"), [True, False, False])
        seen = self.page(self.OUTLINE)
        face, marks = seen["face"], seen["marks"]
        self.assertLess(math.dist((face["x"], face["y"]), (marks["x"], marks["y"])), face["w"] * 0.2, seen)
        self.assertGreater(marks["w"], face["w"])  # They go round the outline, so it isn't only the colour.
        self.assertLess(marks["w"], face["w"] * 1.6)

    def test_outline_stays_on_the_face_while_the_camera_turns(self):
        there = self.add_person(0)
        self.browser("click", "#followFace")
        self.wait_for(lambda: self.rover._following)
        time.sleep(1)
        there[0] = 25
        time.sleep(0.4)  # The robot has to look before it can know.
        moved, looks = [], set()
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            seen = self.page(self.OUTLINE)
            looks.add(self.rover._wanted_look)
            if seen["face"] and seen["marks"]:
                moved.append(abs(seen["face"]["x"] - seen["marks"]["x"]) / seen["face"]["w"])
        self.assertGreater(len(looks), 2)  # The camera was turning.
        self.assertGreater(len(moved), 5)
        self.assertLess(sum(moved) / len(moved), 0.25, moved)  # Parts of the face's width.
        self.assertLess(moved[-1], 0.2)

    def test_outline_turns_with_the_robot_between_looks(self):
        self.add_person(0)
        self.browser("click", "#who")  # One look, and then the robot turns on the spot.
        self.wait_for(self.has_outline)
        self.page("document.getElementById('who').blur()")
        self.press(D)
        self.wait_for(lambda: abs(self.rover._pose[2]) > 0.15)
        self.release(D)
        self.wait_for(lambda: self.wheels() == (0, 0))
        time.sleep(0.3)
        seen = self.page(self.OUTLINE)
        self.assertTrue(seen["face"] and seen["white"], seen)
        self.assertLess(abs(seen["face"]["x"] - seen["white"]["x"]), seen["face"]["w"] * 0.35, seen)

    def test_outlines_are_taken_away(self):
        there = self.add_person(0)

        def nobody():
            there.clear()
            return lambda: there.append(0)

        def switch_off():
            self.browser("click", "#greet")
            return lambda: self.browser("click", "#greet")

        def lose(path):  # As when Wi-Fi drops: no answer, until the page gives up waiting.
            self.page("""{
                window.send = window.send || window.fetch;
                window.fetch = (path, options) => path.startsWith("%s")
                    ? new Promise((_, fail) => options.signal.addEventListener("abort", () => fail(new Error("offline"))))
                    : window.send(path, options);
            }""" % path)
            return lambda: self.page("window.fetch = window.send")

        def asleep():
            self.rover.sleep()
            return lambda: self.rover.wake(self.rover._sleeps)

        def broken():
            self.rover.camera.problem = "unplugged"
            return lambda: setattr(self.rover.camera, "problem", None)

        self.browser("click", "#greet")
        for name, change, seconds in (("nobody", nobody, 1.8), ("switched off", switch_off, 0.6),
                                      ("connection lost", lambda: lose("/state"), 1.4),
                                      ("picture frozen", lambda: lose("/frame"), 2.6),
                                      ("asleep", asleep, 0.6), ("camera broken", broken, 0.6)):
            with self.subTest(name):
                self.wait_for(self.has_outline)
                back = change()
                self.wait_for(lambda: not self.has_outline(), seconds, "the outline was left there")
                time.sleep(0.3)
                self.assertFalse(self.has_outline())
                self.assertIsNone(self.page(self.OUTLINE)["white"])
                back()

    def test_photos_have_no_outlines(self):
        self.add_person(0)
        self.browser("click", "#followFace")
        self.wait_for(lambda: self.page(self.OUTLINE)["marks"])
        time.sleep(0.3)  # So that the photo is of a picture that came after the outline.
        self.browser("click", "#shoot")
        self.wait_for(lambda: self.page("!document.getElementById('photo').hidden"))
        self.assertTrue(self.has_outline())
        self.assertEqual(self.page("""(async () => {
            const photo = document.querySelector("#photo img"), canvas = document.createElement("canvas");
            await photo.decode();
            canvas.width = photo.naturalWidth; canvas.height = photo.naturalHeight;
            const paint = canvas.getContext("2d");
            paint.drawImage(photo, 0, 0);
            const { data } = paint.getImageData(0, 0, canvas.width, canvas.height);
            let marks = 0, face = 0;
            for (let i = 0; i < data.length; i += 4) {
                const near = (...want) => want.every((n, j) => Math.abs(n - data[i + j]) < 14);
                marks += near(255, 255, 255) || near(0x6c, 0xc8, 0xff);
                face += near(0xf2, 0xc9, 0xa1);
            }
            return [marks, face > 500];
        })()"""), [0, True])

    # --- Self-driving -------------------------------------------------------

    COLOURS = {"pink": (0xe8, 0x50, 0x6e), "blue": (0x1b, 0x3f, 0x9c), "green": (0x22, 0xb2, 0x5f)}

    def put_balls(self, **places):
        """Metres ahead and left of where the robot started. The usual places are too far to reach in a test."""
        for colour, where in {"pink": (1.5, 0.1), "blue": (0.9, -0.3), "green": (0.9, 0.45), **places}.items():
            self.rover.camera.balls[colour].place = lambda where=where: where

    def self_news(self):
        return self.rover.state()["self_driving"]

    def says(self):
        return self.page("document.getElementById('selfSays').textContent")

    def pick(self, colour="pink"):
        """Open the panel if need be, choose a ball, and wait until the page outlines it."""
        if not self.shown("selfDrive"):
            self.browser("click", "#openSelfDrive")
        self.browser("click", "[name=ball][value={}]".format(colour))
        self.wait_for(lambda: self.self_news()["what"] == colour and self.page("ballBoxes().length"))

    def is_ready(self):
        """Would Go set it off? After any stop, the page needs a moment to choose the ball again."""
        return "I can see the" in self.says() and self.page("ballBoxes().length") and self.self_news()["outline"]

    def press_go(self):
        time.sleep(max(0, getattr(self, "stopped_at", 0) + 1.05 - time.monotonic()))  # Not a second tap on Stop.
        self.wait_for(self.is_ready)
        self.browser("click", "#go")

    def chase(self, colour="pink"):
        self.pick(colour)
        self.press_go()
        self.wait_for(lambda: self.self_news()["going"] and self.wheels()[0] > 0, message="it didn't set off")
        self.wait_for(lambda: self.is_on_top("stop"))
        self.assertFalse(self.is_going())  # It isn't the page that drives.

    def assert_chase_ends(self, seconds=0.6, why="", stays=0.7):
        """The wheels stop, and stay still with the ball in view, though the page is still open."""
        self.wait_for(lambda: self.wheels() == (0, 0) and not self.self_news()["going"], seconds, "it didn't stop in time")
        self.stopped_at = time.monotonic()
        self.assertIn(why, self.self_news()["ended"]["why"])
        end = time.monotonic() + stays
        while time.monotonic() < end:
            self.assertEqual((self.wheels(), self.self_news()["going"]), ((0, 0), False), "it set off again")
            time.sleep(0.02)

    def hold_up(self, path):
        """Requests to this path wait until the page calls carryOn()."""
        self.page("""{
            const send = window.usual = window.fetch;
            const held = new Promise(done => { window.carryOn = done; });
            window.fetch = async (to, options) => {
                if (to !== "%s") return send(to, options);
                await held;
                return send(to, { ...options, signal: undefined });
            };
        }""" % path)

    def test_choose_a_ball_and_go_to_it(self):
        self.put_balls(green=(0.6, -0.12))
        self.assertFalse(self.shown("selfDrive"))
        self.browser("click", "#openSelfDrive")
        self.wait_for(lambda: self.is_on_top("go"))
        care = self.page("document.getElementById('selfCare').textContent")
        for words in ("on the floor", "away from stairs", "stay close", "can't see stairs going down"):
            self.assertIn(words, care)
        self.assertEqual(self.page("document.querySelector('#balls legend').textContent"), "Chase a ball")
        self.assertEqual(self.page("[...document.querySelectorAll('#balls label')].map(at => at.innerText.trim())"),
                         ["Pink", "Blue", "Green"])
        self.assertIsNone(self.self_news()["number"])  # Nothing is chosen, so nothing looks.
        self.browser("click", "#go")
        self.wait_for(lambda: self.says() == "Choose a ball first.")

        for colour in ("pink", "blue", "green"):
            self.pick(colour)
            self.wait_for(lambda: self.says() == "I can see the {} ball.".format(colour))
        time.sleep(0.5)
        self.assertEqual((self.wheels(), self.told, self.self_news()["going"]), ((0, 0), [], False))
        self.assertFalse(self.shown("stop"))

        self.press_go()
        self.wait_for(lambda: self.wheels()[0] > 0 and self.says() == "Chasing the green ball.")
        for hidden in ("go", "balls", "selfDone", "selfCare"):
            self.assertFalse(self.shown(hidden), hidden)
        self.wait_for(lambda: self.says() == "There! I'm at the green ball.", 8)
        self.wait_for(lambda: self.wheels() == (0, 0), 0.5)
        self.assertTrue(self.is_on_top("stop"))  # It is still on: the ball may roll away.
        self.put_balls(green=(1.2, -0.3))
        self.wait_for(lambda: self.wheels()[0] > 0 and self.says() == "Chasing the green ball.", 6)
        self.put_balls(green=(-3, 0))
        self.wait_for(lambda: "Looking for the green ball" in self.says())
        self.wait_for(lambda: self.wheels() == (0, 0), 0.5)
        self.browser("click", "#stop")
        self.assert_chase_ends(why="Somebody pressed Stop")
        self.wait_for(lambda: self.is_on_top("go") and "Stopped. Somebody pressed Stop." in self.says())
        self.browser("click", "#selfDone")
        self.wait_for(lambda: not self.shown("selfDrive"))
        self.wait_for(lambda: self.self_news()["number"] is None, 1)
        self.assertEqual(self.told, [])

    def assert_each_ends_it(self, ways):
        self.put_balls()
        for name, stop, back, why in ways:
            with self.subTest(name):
                self.chase()
                stop()
                self.assert_chase_ends(why=why)
                if back:
                    back()
                self.wait_for(lambda: not self.is_going() and self.wheels() == (0, 0))

    def test_every_key_and_button_that_stops_a_chase(self):
        pressed, driving = "Somebody pressed Stop", "driving controls"
        keep = lambda key: (lambda: self.press(key), lambda: self.release(key))
        lift = lambda: self.browser("lift")
        self.assert_each_ends_it((
            ("Stop", lambda: self.browser("click", "#stop"), None, pressed),
            ("a finger down on Stop", lambda: self.browser("touch", "#stop"), lift, pressed),
            ("Space", *keep(SPACE), pressed),
            ("Escape", *keep(ESCAPE), pressed),
            ("the middle of the pad", lambda: self.browser("touch", "#drive", 0, 0), lift, ""),
            ("Auto-stop switched off", lambda: self.browser("click", "#autoStop"),
             lambda: self.browser("click", "#autoStop"), "Auto-stop was switched off"),
        ))

    def test_a_person_who_drives_takes_over_from_a_chase(self):
        self.put_balls()
        for name, begin, end in (("pad", lambda: self.browser("touch", "#drive", 0, -0.8), lambda: self.browser("lift")),
                                 ("key", lambda: self.press(S), lambda: self.release(S))):
            with self.subTest(name):
                self.chase()
                begin()
                self.wait_for(lambda: self.wheels()[0] < 0, 0.6, "it didn't do what the person wants")
                self.assertFalse(self.self_news()["going"])
                end()
                self.assert_stops()
                self.assert_chase_ends()

    def test_losing_or_hiding_the_page_ends_a_chase(self):
        gone = "The page that pressed Go was closed, or lost its connection"

        def hide(hidden):
            self.page("""Object.defineProperty(document, "hidden", { configurable: true, get: () => %s });
                         document.dispatchEvent(new Event("visibilitychange"))""" % json.dumps(hidden))

        def offline():  # As when Wi-Fi drops. The page can't say that it should stop.
            self.page("""window.send = window.fetch;
                         window.fetch = (path, options) => new Promise((_, fail) =>
                             options.signal.addEventListener("abort", () => fail(new Error("offline"))));""")

        self.put_balls()
        for name, lose, back, seconds, why in (
                ("hidden", lambda: hide(True), lambda: hide(False), 0.6, "Somebody pressed Stop"),
                ("another window in front", lambda: self.page("dispatchEvent(new Event('blur'))"), None, 0.6, ""),
                ("Wi-Fi drops", offline, lambda: self.page("window.fetch = window.send"), DRIVE_TIMEOUT + 0.5, gone),
                ("the page hangs", lambda: self.page("setTimeout(() => { const end = Date.now() + 1500; while (Date.now() < end); })"),
                 None, DRIVE_TIMEOUT + 0.5, gone)):
            with self.subTest(name):
                self.chase()
                lose()
                self.assert_chase_ends(seconds, why, stays=1)
                if back:
                    back()
                    self.assert_chase_ends(why=why)  # Not even now that the page is back.
        for name, leave in (("loaded again", "location.reload()"), ("closed", "location.href = 'about:blank'")):
            with self.subTest(name):
                self.wait_for(lambda: self.page("document.readyState") == "complete" and self.shown("openSelfDrive"))
                self.chase()
                self.page(leave)
                self.assert_chase_ends(DRIVE_TIMEOUT + 0.5)

    def test_a_chase_ends_when_something_else_takes_over_the_page(self):
        self.laptop()
        self.put_balls()
        self.chase()
        self.browser("click", "#openKeys")
        self.assert_chase_ends()
        self.browser("click", "#keysDone")
        self.chase()
        self.browser("click", "#battery")  # This asks whether to turn the robot off.
        self.assert_chase_ends()
        self.browser("click", "#keepOn")
        self.chase()
        self.rover.power_off = mock.Mock(side_effect=OSError("not allowed"))
        with self.assertRaises(OSError):
            self.rover.turn_off()  # As if from another page.
        self.assert_chase_ends(why="turning off")

    def test_sleep_ends_a_chase_and_waking_does_not_bring_it_back(self):
        self.put_balls()
        self.chase()
        self.browser("click", "#sleep")
        self.wait_for(self.is_asleep, 2)
        self.assert_chase_ends()
        self.wake()
        self.wait_for(lambda: self.rover.distance.seen and self.page("ballBoxes().length"))  # It looks for it again,
        self.assert_chase_ends(stays=1)  # but only Go moves the wheels.
        self.press_go()
        self.wait_for(lambda: self.wheels()[0] > 0)

    def test_a_late_go_cannot_set_it_off(self):
        self.put_balls()
        self.pick()
        self.hold_up("/self-drive/go")
        self.browser("click", "#go")
        self.wait_for(lambda: self.is_on_top("stop"))  # At once, before the robot has answered.
        self.assertEqual(self.says(), "Setting off…")
        self.browser("click", "#stop")
        self.wait_for(lambda: not self.shown("stop"))
        self.page("carryOn()")
        end = time.monotonic() + 1
        while time.monotonic() < end:
            self.assertEqual((self.wheels(), self.self_news()["going"]), ((0, 0), False))
            time.sleep(0.02)

    def test_a_stop_on_another_page_overtakes_a_go_on_its_way(self):
        self.put_balls()
        self.pick()
        self.wait_for(self.is_ready)
        self.hold_up("/self-drive/go")
        self.browser("click", "#go")
        self.wait_for(lambda: self.is_on_top("stop"))
        self.rover.drive(0, 0, 0.2, "another page", 1, 1)
        self.page("carryOn()")
        end = time.monotonic() + 1
        while time.monotonic() < end:
            self.assertEqual((self.wheels(), self.self_news()["going"]), ((0, 0), False))
            time.sleep(0.02)
        self.wait_for(self.is_ready)  # The page looks for the ball again, and only a new press sets it off.
        self.page("window.fetch = window.usual")
        self.browser("click", "#go")
        self.wait_for(lambda: self.wheels()[0] > 0)

    def test_the_page_keeps_listening_while_the_answer_to_go_is_late(self):
        """The robot refuses Go, and the page hears that this number is over before it hears why."""
        self.put_balls()
        self.pick()
        self.wait_for(self.is_ready)
        self.page("""{
            const send = window.fetch;
            const held = new Promise(done => { window.carryOn = done; });
            window.fetch = async (to, options) => {
                const reply = await send(to, options);
                if (to === "/self-drive/go") await held;
                return reply;
            };
        }""")
        with mock.patch.object(type(self.rover.self_driving), "_not_ready", lambda _: "Somebody is driving. Let go first"):
            number = self.self_news()["number"]
            self.browser("click", "#go")
            self.wait_for(lambda: self.self_news()["number"] != number)
        self.wait_for(lambda: self.is_ready() and self.is_on_top("go"), 3, "the page stopped listening to the robot")
        newer = self.self_news()["number"]
        self.assertGreater(newer, number)
        self.page("carryOn()")
        self.wait_for(lambda: "Somebody is driving. Let go first." in self.says())  # It still says why.
        time.sleep(0.4)
        self.assertEqual(self.self_news()["number"], newer)  # That late answer doesn't end the new number.
        self.assertEqual((self.wheels(), self.self_news()["going"]), ((0, 0), False))

    def test_space_and_escape_overtake_a_go_from_another_page(self):
        self.put_balls()
        for key in (SPACE, ESCAPE):
            with self.subTest(key=key[1]):
                driving = self.rover.self_driving
                number = driving.choose("pink")  # Another page, where Go is about to be pressed.
                end = time.monotonic() + 0.6
                while time.monotonic() < end:  # By then, this page has heard that a ball is chosen.
                    self.assertTrue(driving.still_here(number))
                    time.sleep(0.05)
                self.press(key)
                self.wait_for(lambda: not driving.still_here(number), 1)
                self.release(key)
                with self.assertRaisesRegex(BusyError, "too late"):
                    driving.go(number)

    def test_the_ball_is_looked_for_again_after_driving_by_hand(self):
        self.put_balls()
        self.pick()
        self.press(W)
        self.assert_drives()
        self.wait_for(lambda: self.says() == "I'll look for the ball when you let go.")
        self.assertIsNone(self.self_news()["number"])
        self.release(W)
        self.assert_stops()
        self.wait_for(self.is_ready)
        self.assertEqual(self.wheels(), (0, 0))

    def test_closing_the_panel_while_a_ball_is_being_chosen(self):
        self.put_balls()
        self.hold_up("/self-drive/choose")
        self.browser("click", "#openSelfDrive")
        self.browser("click", "[name=ball][value=pink]")
        self.browser("click", "#selfDone")
        self.page("carryOn()")
        time.sleep(DRIVE_TIMEOUT + 0.5)
        self.assertIsNone(self.self_news()["number"])  # Nothing goes on looking,
        self.pick()  # and it can be opened again.

    def test_a_quick_second_tap_on_stop_does_nothing_else(self):
        self.put_balls()
        self.addCleanup(self.browser, "size")
        for size in ((390, 844), (568, 320), (1280, 800)):
            with self.subTest(size=size):
                self.set_size(size)
                self.chase()
                self.page("""document.getElementById("stop").addEventListener("pointerdown", () => {
                    const began = performance.now(), again = setInterval(() => { // As if it were just under the finger.
                        if (performance.now() - began > 850) clearInterval(again); else document.getElementById("go").click();
                    }, 50);
                }, { once: true })""")
                self.browser("click", "#stop")
                self.assert_chase_ends(why="Somebody pressed Stop", stays=1)

    def test_every_page_can_stop_a_chase(self):
        self.put_balls()
        stops = (("Stop", lambda: self.browser("click", "#stop"), None),
                 ("Space", lambda: self.press(SPACE), lambda: self.release(SPACE)),
                 ("Escape", lambda: self.press(ESCAPE), lambda: self.release(ESCAPE)))
        for name, stop, back in stops:
            with self.subTest(name):
                driving, there = self.rover.self_driving, threading.Event()  # Another page, which isn't told to stop.
                numbers, pressed = [driving.choose("pink")], threading.Event()

                def tell():
                    while not there.wait(0.1):
                        # Like the page: if a busy computer made it miss its turn before Go, it chooses again.
                        if not driving.still_here(numbers[-1]) and not pressed.is_set():
                            numbers.append(driving.choose("pink"))

                threading.Thread(target=tell, daemon=True).start()
                self.addCleanup(there.set)
                self.wait_for(lambda: self.self_news()["outline"])
                pressed.set()
                driving.go(numbers[-1])
                self.wait_for(lambda: self.wheels()[0] > 0 and self.is_on_top("stop"))
                self.wait_for(lambda: self.says() == "Chasing the pink ball.")
                stop()
                self.assert_chase_ends(why="Somebody pressed Stop")
                there.set()
                if back:
                    back()
                self.wait_for(lambda: not self.shown("selfDrive"))  # It wasn't open on this page.

    def test_go_says_why_it_cannot(self):
        self.put_balls()
        self.pick()
        self.browser("click", "#autoStop")
        self.wait_for(lambda: self.says() == "Can't go yet. Auto-stop is off. It must be on.")
        self.browser("click", "#go")
        self.wait_for(lambda: self.is_on_top("go") and "Auto-stop is off" in self.says())
        self.browser("click", "#autoStop")
        self.wait_for(lambda: self.rover.auto_stop)
        time.sleep(0.8)  # Switching it on doesn't set it off.
        self.assertEqual((self.wheels(), self.self_news()["going"]), ((0, 0), False))

        reading = self.rover.distance
        self.rover.distance = None
        self.pick("green")
        self.wait_for(lambda: "distance sensor isn't working" in self.says())
        self.browser("click", "#go")
        time.sleep(0.4)
        self.assertEqual((self.wheels(), self.self_news()["going"]), ((0, 0), False))
        self.rover.distance = Gauge("distance", lambda: None, 0.05)
        self.pick("pink")
        self.wait_for(lambda: "Auto-stop can't see anything yet. Put a hand in front of the sensor to check it."
                      in self.says())  # Before Go.
        self.rover.distance = reading
        self.wait_for(lambda: self.says() == "I can see the pink ball.")

    def test_a_chase_is_slow_though_the_page_is_on_fast(self):
        self.put_balls()
        self.browser("click", "[name=speed][value='0.6']")
        self.chase()
        fastest = 0
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            fastest = max(fastest, *self.wheels())
            time.sleep(0.01)
        most = 0.2 * self.rover._drive.max_motor_speed
        self.assertGreater(fastest, most * 0.9)
        self.assertLess(fastest, most * 1.3)  # The outer wheel goes a bit faster in a bend.
        self.browser("click", "#stop")

    def test_go_switches_follow_face_off(self):
        self.put_balls()
        self.rover.greeter.save("", "Ada", "Hi", b"photo")
        self.browser("click", "#followFace")
        self.wait_for(lambda: self.rover.greeter.following)
        self.browser("click", "#openSelfDrive")
        self.browser("click", "[name=ball][value=pink]")
        self.rover.look(0, 0)  # Follow face may have turned the camera away from the ball.
        self.wait_for(lambda: self.self_news()["outline"])
        self.press_go()
        self.wait_for(lambda: self.wheels()[0] > 0)
        self.assertFalse(self.rover.greeter.following)
        self.wait_for(lambda: self.page("document.getElementById('followFace').getAttribute('aria-pressed')") == "false")
        self.page("document.getElementById('followFace').click()")
        time.sleep(0.4)
        self.assertFalse(self.rover.greeter.following)
        self.assertTrue(self.self_news()["going"])
        self.browser("click", "#stop")

    def test_the_ball_is_outlined_and_the_panel_fits_on_every_screen(self):
        self.addCleanup(self.browser, "size")
        self.wait_for_mount()
        self.put_balls(pink=(0.45, 0))
        self.pick()
        near = "(...got) => got[3] > 250 && [{}, {}, {}].every((n, i) => Math.abs(n - got[i]) < 3)"
        outline = self.OUTLINE.replace("near(0xf2, 0xc9, 0xa1)", near.format(*self.COLOURS["pink"]))
        self.rover.distance = Gauge("distance", lambda: None, 0.05)  # So that nothing else is drawn,
        self.page("document.getElementById('showLines').click()")  # nor the path lines.
        self.rover.distance.seen = True
        boxes = """[...document.querySelectorAll("#balls label, #selfDrive .pill, #selfDrive p")]
            .filter(at => at.offsetParent).map(at => at.getBoundingClientRect())
            .map(({ left, top, right, bottom }) => [left, top, right, bottom])"""
        for going in (False, True):
            for size in ((320, 568), *self.SIZES):
                with self.subTest(size=size, going=going):
                    self.set_size(size)
                    if going and not self.self_news()["going"]:
                        self.put_balls(pink=(1.5, 0))
                        self.chase()
                    self.wait_for(lambda: self.page("ballBoxes().length"))
                    time.sleep(0.15)
                    view, seen = self.page("[document.querySelector('.view').getBoundingClientRect().toJSON(), %s]" % boxes)
                    self.assertEqual(len(seen), 2 if going else 7)
                    for i, one in enumerate(seen):
                        self.assertTrue(one[0] >= view["left"] and one[1] >= view["top"] and one[2] <= view["right"]
                                        and one[3] <= view["bottom"], one)
                        self.assertFalse([other for other in seen[i + 1:] if self.overlap(one, other)], one)
                    if going:
                        self.assertTrue(self.is_on_top("stop"))
                        self.assertGreaterEqual(seen[0][2] - seen[0][0], (view["right"] - view["left"]) * 0.9)  # Large.
                        self.assertGreaterEqual(seen[0][3] - seen[0][1], 52)
                        continue
                    self.assertTrue(all(self.is_on_top(id) for id in ("go", "selfDone")))
                    found = self.page(outline)
                    ball, ring = found["face"], found["white"]
                    self.assertLess(math.dist((ball["x"], ball["y"]), (ring["x"], ring["y"])), 3, found)
                    self.assertTrue(ball["w"] < ring["w"] < ball["w"] * 2.5, found)
                    self.assertIsNone(found["marks"])
                    self.assertGreater(ball["y"], seen[-1][3])  # The panel leaves the floor close by in view.
        self.wait_for(lambda: self.page(outline)["marks"])  # The marks show that it is being followed.
        self.browser("click", "#stop")

    def test_the_outline_goes_when_the_ball_does(self):
        self.put_balls()
        self.pick()
        self.put_balls(pink=(-3, 0))
        self.wait_for(lambda: not self.page("ballBoxes().length"), 1.8)
        self.wait_for(lambda: "I can't see the pink ball yet" in self.says())
        self.put_balls()
        self.wait_for(lambda: self.page("ballBoxes().length"))
        self.browser("click", "#selfDone")
        self.wait_for(lambda: not self.page("ballBoxes().length"), 1)

    def test_page_icons_decode_in_browser(self):
        loaded = self.page("""Promise.all([...document.querySelectorAll('link[rel="icon"], link[rel="apple-touch-icon"]')].map(
            async link => {
                const img = new Image();
                img.src = link.href;
                await img.decode();
                return { rel: link.rel, type: link.type || "", w: img.naturalWidth, h: img.naturalHeight };
            }))""")
        self.assertEqual([(item["rel"], item["type"]) for item in loaded], [
            ("icon", "image/png"),
            ("icon", "image/svg+xml"),
            ("apple-touch-icon", ""),
        ])
        self.assertEqual((loaded[0]["w"], loaded[0]["h"]), (32, 32))
        self.assertTrue(loaded[1]["w"] > 0 and loaded[1]["w"] == loaded[1]["h"], loaded[1])
        self.assertEqual((loaded[2]["w"], loaded[2]["h"]), (180, 180))


if __name__ == "__main__":
    unittest.main()
