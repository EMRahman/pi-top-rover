"""Tests for sleeping and waking up. No robot is needed: the parts are pretend and the times short."""

import http.client
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from rover import robot, simulator
from rover.face import AWAKE, OPENED, SNORES, Eyes, Face, draw
from rover.faces import Greeter
from rover.pin import Pin
from rover.robot import AsleepError, BusyError, CameraFeed, DistanceSensor, Gauge, Output, Rover, speak
from rover.server import make_server
from tests.test_rover import FakeImage, RecordingDrive

NEVER = 1000.0


class Sensor:
    """A pretend distance sensor that says when it is switched on and off."""

    def __init__(self):
        self.level = 1.0
        self.log = []
        self.can_read = threading.Event()
        self.can_read.set()
        self.can_start = threading.Event()
        self.can_start.set()
        self.broken = None
        self.reads = 0

    def start(self):
        self.can_start.wait(5)
        if self.broken:
            raise OSError(self.broken)
        self.log.append("on")

    def stop(self):
        self.log.append("off")

    def read(self):
        level = self.level
        self.reads += 1
        self.can_read.wait(5)
        return level


class Engine:
    """Sees Ada in every picture."""

    looks = 0

    def learn(self, photo):
        return [1.0], photo

    def look_where(self, picture):
        self.looks += 1
        return [([1.0], (0.7, 0.4, 0.2, 0.2))]

    def find(self, picture):
        return [(0.7, 0.4, 0.2, 0.2)]


class SleepTest(unittest.TestCase):
    def setUp(self):
        self.set(SLEEP_AFTER=NEVER, SLEEP_WARNING=0.4)
        self.motors, self.mount, self.sensor, self.engine = RecordingDrive(), simulator.PanTilt(), Sensor(), Engine()
        self.camera_log, self.said = [], []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.battery_reads = []
        self.rover = Rover(
            drive=self.motors, pan_tilt=self.mount, camera=CameraFeed(self.open_camera),
            voice=Output("voice", lambda text, over: self.said.append(text)),
            battery=Gauge("battery", lambda: self.battery_reads.append(1) or {"percent": 50, "charging": False}, 0.05),
            distance=Gauge("distance", self.sensor.read, 0.02, self.sensor.start, self.sensor.stop),
            guide_file=Path(folder.name) / "guide.json")
        self.rover.greeter = Greeter(self.rover.camera.latest, self.rover.greet, lambda: self.engine,
                                     folder.name, every=0.05, mount=self.rover)
        self.rover.greeter.save("", "Ada", "Hi Ada", b"a")
        self.rover.start()
        self.pin = Pin(Path(folder.name) / "pin.json")
        self.server = make_server(self.rover, self.pin, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.rover.camera.rest)
        self.addCleanup(self.rover.close)
        self.addCleanup(self.rover.greeter.watch, False)
        self.addCleanup(self.rover.greeter.follow, False)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        for event in (self.motors.can_stop, self.motors.can_move, self.sensor.can_read, self.sensor.can_start):
            self.addCleanup(event.set)
        self.wait_for(lambda: self.rover._wheels_stopped() and self.rover.distance.answered)
        self.motors.calls.clear()

    def set(self, **constants):
        for name, value in constants.items():
            patch = mock.patch.object(robot, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def open_camera(self, store):
        self.camera_log.append("on")
        sending = threading.Event()

        def send():
            while not sending.wait(0.02):
                store(FakeImage())

        threading.Thread(target=send, daemon=True).start()
        return lambda: (sending.set(), self.camera_log.append("off"))

    def wait_for(self, check, seconds=2.0, message="took too long"):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, message)
            time.sleep(0.005)

    def call(self, method, path, data=None, cookie=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            connection.request(method, path, None if data is None else json.dumps(data),
                               {"Cookie": "rover=" + (self.pin.cookie if cookie is None else cookie)})
            reply = connection.getresponse()
            return reply.status, reply.read()
        finally:
            connection.close()

    def state(self, query=""):
        return json.loads(self.call("GET", "/state" + query)[1])

    def drive(self, y=1, **changes):
        data = dict({"x": 0, "y": y, "speed": 0.2, "client": "t", "seq": 1, "press": 1}, **changes)
        status, body = self.call("POST", "/drive", data)
        return status, json.loads(body)

    def wake(self):
        status, body = self.call("POST", "/wake", {"sleep": self.state()["sleep_number"]})
        self.assertEqual(status, 200, body)

    def is_asleep(self):
        return self.rover.state()["sleep"] == "asleep"

    def servos(self):
        return self.mount.pan_servo.target_angle, self.mount.tilt_servo.target_angle

    # --- Going to sleep -----------------------------------------------------

    def test_sleeping_stops_the_wheels_first_and_nothing_moves_while_asleep(self):
        self.assertEqual(self.call("POST", "/look", {"pan": 20, "tilt": 10})[0], 200)
        self.call("GET", "/frame?after=0")
        self.assertEqual(self.drive()[0], 200)
        self.wait_for(lambda: "move" in self.motors.calls)
        self.motors.can_stop.clear()
        going = threading.Thread(target=self.rover.sleep)
        going.start()
        self.wait_for(lambda: "stop" in self.motors.calls)
        time.sleep(0.15)
        self.assertEqual((self.camera_log, self.sensor.log), (["on"], []))  # These wait for the wheels,
        self.drive(seq=2)  # but the robot can't be driven any more.
        self.drive(seq=1, press=1, client="phone")
        self.motors.can_stop.set()
        going.join(2)
        self.assertTrue(self.is_asleep())
        self.motors.calls.clear()
        servos = self.servos()

        for press, client in ((1, "t"), (2, "t"), (1, "tablet")):
            status, answer = self.drive(seq=10 + press, press=press, client=client)
            self.assertEqual((status, answer["error"]), (503, "The robot is asleep. Press Wake up first."))
        for path, data in (("/look", {"pan": -40, "tilt": -20}), ("/say", {"text": "Beep"}), ("/faces/test", {}),
                           ("/faces/watch", {"on": True}), ("/faces/follow", {"on": True})):
            status, body = self.call("POST", path, data)
            self.assertEqual((status, json.loads(body)["error"]), (503, "The robot is asleep. Press Wake up first."), path)
        self.assertFalse(self.rover.drive(0, 1, 1))  # Not only on the web.
        with self.assertRaises(AsleepError):
            self.rover.look(5, 5)
        with self.assertRaises(AsleepError):
            self.rover.say("Beep")
        self.rover.turn_towards(30, 30)
        self.assertEqual(self.drive(0, seq=99)[0], 200)  # A stop is always obeyed.
        time.sleep(0.3)
        self.assertTrue(self.is_asleep())
        self.assertNotIn("move", self.motors.calls)
        self.assertEqual(self.servos(), servos)
        self.assertEqual(self.said, [])
        self.assertEqual(self.rover.state()["look"], [20, 10])

    def test_stays_awake_if_the_wheels_may_still_be_turning(self):
        self.set(STOP_TIMEOUT=0.2)
        self.call("GET", "/frame?after=0")
        self.drive()
        self.wait_for(lambda: "move" in self.motors.calls)
        self.motors.can_stop.clear()
        status, body = self.call("POST", "/sleep", {})
        self.assertEqual(status, 503)
        self.assertIn("staying awake", json.loads(body)["error"])
        self.assertEqual((self.state()["sleep"], self.camera_log, self.sensor.log), ("awake", ["on"], []))
        self.motors.can_stop.set()
        self.wait_for(self.rover._wheels_stopped)
        self.motors.calls.clear()
        self.drive(seq=2)  # The press from before is over,
        time.sleep(0.15)
        self.assertNotIn("move", self.motors.calls)
        self.drive(seq=3, press=2)  # and a new one drives.
        self.wait_for(lambda: "move" in self.motors.calls)

    def test_nothing_turns_the_camera_on_while_asleep(self):
        self.assertEqual(self.call("GET", "/frame?after=0"), (200, b"picture"))
        self.rover.greeter.watch(True)
        self.rover.greeter.follow(True)
        self.wait_for(lambda: self.engine.looks > 2 and "Hi Ada" in self.said)
        self.assertEqual(self.call("POST", "/sleep", {})[0], 200)
        self.assertEqual(self.camera_log, ["on", "off"])
        time.sleep(0.1)  # For a look that had already begun.
        looks, servos = self.engine.looks, self.servos()
        state = self.state()
        self.assertTrue(state["greeting"] and state["following"])  # The switches stay as they were.
        started = time.monotonic()
        self.assertEqual(self.call("GET", "/frame?after=0")[0], 204)
        self.assertIsNone(self.rover.camera.latest())
        self.assertEqual(self.call("POST", "/faces/test", {})[0], 503)
        self.assertLess(time.monotonic() - started, 0.5)  # They don't wait for a picture either.
        time.sleep(0.4)
        self.assertEqual((self.camera_log, self.engine.looks, self.servos()), (["on", "off"], looks, servos))
        self.assertNotIn("faces", self.state()["problems"])

        self.wake()  # Both carry on, with the same person and without looking away first.
        self.wait_for(lambda: self.engine.looks > looks + 2)
        self.assertEqual(self.camera_log, ["on", "off", "on"])
        self.assertNotEqual(self.rover._wanted_look, (0, 0))

    def held_up(self, owner, name):
        """Hold up a call that is just about to begin. Gives when it got there, and what lets it go."""
        there, go, call = threading.Event(), threading.Event(), getattr(owner, name)
        self.addCleanup(go.set)

        def wait(*args):
            there.set()
            go.wait(5)
            return call(*args)

        patch = mock.patch.object(owner, name, wait)
        patch.start()
        self.addCleanup(patch.stop)
        return there, go

    def fall_asleep(self):
        """Begin to sleep on another thread. Gives a list that is filled once sleep() has returned."""
        done = []
        thread = threading.Thread(target=lambda: (self.rover.sleep(), done.append(self.servos())))
        thread.start()
        self.addCleanup(thread.join, 5)
        self.wait_for(self.is_asleep)
        return done

    def assert_still_once_asleep(self, there, go):
        self.assertTrue(there.wait(2))
        done = self.fall_asleep()
        time.sleep(0.2)
        self.assertEqual(done, [], "it said it was asleep while the mount could still move")
        go.set()
        self.wait_for(lambda: done)
        time.sleep(0.8)  # Longer than a nod takes.
        self.assertEqual(self.servos(), done[0])

    def test_the_mount_never_turns_after_going_to_sleep(self):
        """Even if the motor thread was just about to turn it."""
        there, go = self.held_up(self.rover, "_point")
        self.rover.look(30, 25)
        self.assert_still_once_asleep(there, go)

    def test_the_mount_never_nods_after_going_to_sleep(self):
        self.rover.look(0, 20)
        self.wait_for(lambda: self.servos()[1] < -20 and self.rover._settle_at is None)
        self.rover.look(0, 5)  # Looking down, it nods a moment afterwards.
        self.wait_for(lambda: self.rover._settle_at is not None)
        self.assert_still_once_asleep(*self.held_up(self.rover, "_point"))

    def test_a_look_that_has_not_begun_is_dropped(self):
        self.wait_for(lambda: self.rover._settle_at is None)
        servos = self.servos()
        there, go = self.held_up(self.rover, "_apply_look")
        self.assertTrue(there.wait(1))
        self.rover.look(30, 25)
        self.fall_asleep()
        go.set()
        time.sleep(0.3)
        self.assertEqual(self.servos(), servos)
        self.wake()
        time.sleep(0.3)
        self.assertEqual(self.servos(), servos)  # Nor does waking up turn it.

    def test_stays_awake_if_the_mount_is_stuck(self):
        self.set(STOP_TIMEOUT=0.2)
        there, go = self.held_up(self.rover, "_point")
        self.rover.look(30, 25)
        self.assertTrue(there.wait(1))
        with self.assertRaisesRegex(BusyError, "camera mount.*staying awake"):
            self.rover.sleep()
        self.assertEqual((self.state()["sleep"], self.sensor.log), ("awake", []))
        go.set()
        self.wait_for(lambda: self.servos()[0] > 30)
        self.rover.sleep()
        self.assertTrue(self.is_asleep())

    def test_the_camera_is_off_once_it_is_asleep(self):
        """Even if it was just about to go on."""
        there, go = self.held_up(self.rover.camera, "_open")
        threading.Thread(target=self.rover.camera.latest, daemon=True).start()
        self.assertTrue(there.wait(1))
        done = self.fall_asleep()
        time.sleep(0.2)
        self.assertEqual(done, [], "it said it was asleep while the camera could still go on")
        go.set()
        self.wait_for(lambda: done)
        self.assertEqual(self.camera_log, ["on", "off"])
        time.sleep(0.2)
        self.assertEqual(self.camera_log, ["on", "off"])

    def test_a_camera_that_stopped_sending_pictures_is_off_too(self):
        self.set(CAMERA_STALE_AFTER=0.1)
        closing, go, off = threading.Event(), threading.Event(), []
        self.addCleanup(go.set)
        feed = CameraFeed(lambda store: lambda: (closing.set(), go.wait(5), off.append(True)))
        threading.Thread(target=feed.latest, daemon=True).start()
        self.assertTrue(closing.wait(2))
        resting = threading.Thread(target=feed.rest)
        resting.start()
        time.sleep(0.2)
        self.assertTrue(resting.is_alive(), "it said it was off while it was still closing")
        go.set()
        resting.join(1)
        self.assertEqual((resting.is_alive(), off), (False, [True]))

    def test_a_stuck_camera_does_not_keep_it_awake(self):
        self.set(CAMERA_OFF_TIMEOUT=0.2)
        there, go = self.held_up(self.rover.camera, "_open")
        threading.Thread(target=self.rover.camera.latest, daemon=True).start()
        self.assertTrue(there.wait(1))
        started = time.monotonic()
        self.rover.sleep()
        self.assertLess(time.monotonic() - started, 1)
        self.assertTrue(self.is_asleep())
        self.assertEqual(self.sensor.log, ["off"])
        go.set()  # It goes off as soon as it can.
        self.wait_for(lambda: self.camera_log == ["on", "off"])

    def test_outlines_go_with_sleep_even_if_a_look_was_under_way(self):
        self.rover.greeter.watch(True)
        self.wait_for(lambda: self.state()["faces"])
        there, go = self.held_up(self.engine, "look_where")
        self.assertTrue(there.wait(1))
        self.rover.sleep()
        self.assertIsNone(self.state()["faces"])
        go.set()
        time.sleep(0.2)
        self.assertIsNone(self.rover.greeter.outlines())
        looks = self.engine.looks
        for _ in range(5):
            self.assertIsNone(self.state()["faces"])
        self.assertEqual((self.engine.looks, self.camera_log), (looks, ["on", "off"]))  # Asking wakes nothing.
        self.wake()
        self.wait_for(lambda: self.state()["faces"])

    def test_a_picture_someone_is_waiting_for_ends_with_sleep(self):
        feed = CameraFeed(lambda store: lambda: None)  # On, but never sends anything.
        got = []
        waiting = [threading.Thread(target=lambda: got.append(feed.latest(5))),
                   threading.Thread(target=lambda: got.append(feed.frame(0, 5)))]
        for thread in waiting:
            thread.start()
        time.sleep(0.1)
        feed.rest()
        for thread in waiting:
            thread.join(1)
        self.assertEqual(got, [None, None])

    def test_switching_off_follow_face_while_asleep_leaves_the_mount_alone(self):
        self.rover.greeter.follow(True)
        # As far as it goes, and the mount has got there. Asleep before that, it wakes to where the mount was left.
        self.wait_for(lambda: self.rover._applied_look == self.rover._wanted_look and self.rover._wanted_look[0] == -robot.PAN_LIMIT,
                      5)
        self.rover.sleep()
        time.sleep(0.1)
        servos, look = self.servos(), self.rover.state()["look"]
        self.assertNotEqual(look, [0, 0])
        self.rover.greeter.follow(False)
        time.sleep(0.2)
        self.assertEqual((self.servos(), self.rover.state()["look"]), (servos, look))
        self.wake()
        time.sleep(0.2)
        self.assertEqual((self.servos(), self.rover.state()["look"]), (servos, look))

    def program(self, script):
        """A stand-in for espeak-ng, which keeps what it is told to say in heard, one line each."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path, heard = Path(folder.name) / "espeak-ng", Path(folder.name) / "heard"
        heard.write_text("")
        path.write_text('#!/bin/sh\ncd "$(dirname "$0")"\n(cat; echo) >> heard\n' + script + "\n")
        path.chmod(0o755)
        patch = mock.patch("rover.robot.shutil.which", return_value=str(path))
        patch.start()
        self.addCleanup(patch.stop)
        return heard

    def test_words_are_cut_short_and_the_rest_are_dropped(self):
        heard = self.program("echo $$ > pid; [ -e quick ] || exec sleep 30")
        self.rover.voice = Output("voice", speak)
        for text in ("one", "two", "three"):
            self.rover.say(text)
        pid = heard.with_name("pid")
        self.wait_for(lambda: pid.exists() and pid.read_text().strip())
        self.assertEqual(self.state()["speaking"], "one")
        started = time.monotonic()
        with mock.patch.object(robot.log, "exception") as fault:
            self.rover.sleep()
            self.assertLess(time.monotonic() - started, 0.6)
            with self.assertRaises(ProcessLookupError):  # It is quiet by the time that it is asleep.
                os.kill(int(pid.read_text()), 0)
            self.assertIsNone(self.state()["speaking"])
            self.rover.greet("Hi")  # Someone was recognised at that very moment.
            time.sleep(0.3)
        self.assertEqual(heard.read_text(), "one\n")
        fault.assert_not_called()  # Being cut short isn't a fault.
        self.assertNotIn("voice", self.state()["problems"])

        heard.with_name("quick").touch()
        self.wake()
        self.rover.say("four")  # It talks again once awake.
        self.wait_for(lambda: heard.read_text() == "one\nfour\n")

    def test_words_about_to_be_spoken_are_dropped_too(self):
        heard = self.program("exec sleep 30")
        over = threading.Event()
        over.set()  # Put to sleep after the words were taken from the queue, before they began.
        started = time.monotonic()
        speak("one", over)
        self.assertLess(time.monotonic() - started, 0.5)

        begin = threading.Event()
        self.addCleanup(begin.set)
        voice = Output("voice", lambda text, over: (begin.wait(2), self.said.append((text, over.is_set()))))
        voice.put("two")
        self.wait_for(lambda: voice.current == "two")
        with mock.patch.object(robot, "HUSH_TIMEOUT", 0.1):  # It never waits for ever.
            voice.hush()
        voice.put("three")
        begin.set()
        self.wait_for(lambda: self.said == [("two", True), ("three", False)])

    def test_speaking_and_its_faults(self):
        heard = self.program("[ -e broken ] && echo 'no sound card' >&2 && exit 1; exit 0")
        speak("-v is not an option", threading.Event())
        self.assertEqual(heard.read_text(), "-v is not an option\n")
        heard.with_name("broken").touch()
        with self.assertRaisesRegex(RuntimeError, "Speech failed: no sound card"):
            speak("Hi", threading.Event())
        self.program("exec sleep 30")
        with mock.patch.object(robot, "SPEAK_TIMEOUT", 0.2), self.assertRaisesRegex(RuntimeError, "Speech failed"):
            speak("Hi", threading.Event())

    def test_map_settings_and_switches_are_kept(self):
        self.rover.auto_stop = False
        self.wait_for(lambda: self.rover.state()["objects"])
        before = self.rover.state()
        self.rover.sleep()
        time.sleep(1.2)  # Silence for a second would rub things out if the sensor was on.
        self.sensor.level = None
        self.wake()
        self.wait_for(lambda: self.rover.state()["sleep"] == "awake")
        time.sleep(1.2)
        after = self.rover.state()
        for key in ("objects", "objects_id", "trail_id", "pose", "look", "guide", "auto_stop", "greeting", "following"):
            self.assertEqual(after[key], before[key], key)

    def test_battery_is_still_read_but_less_often(self):
        self.wait_for(lambda: len(self.battery_reads) > 3)
        self.rover.sleep()
        time.sleep(0.1)
        reads = len(self.battery_reads)
        time.sleep(0.4)
        self.assertEqual(len(self.battery_reads), reads)
        self.assertEqual(self.state()["battery"]["percent"], 50)
        self.wake()
        self.wait_for(lambda: len(self.battery_reads) > reads + 3, 0.5)  # As often as before, at once.

    def test_turning_off_works_while_asleep(self):
        self.rover.sleep()
        self.rover.power_off = mock.Mock()
        self.assertEqual(self.call("POST", "/turn-off", {})[0], 200)
        self.rover.power_off.assert_called_once()
        self.assertTrue(self.state()["turning_off"])
        for path, data in (("/sleep", {}), ("/wake", {"sleep": self.state()["sleep_number"]})):
            status = self.call("POST", path, data)[0]
            self.assertEqual(status, 503 if path == "/wake" else 200)
        self.assertTrue(self.is_asleep())

    def test_closing_while_asleep_ends(self):
        self.rover.sleep()
        self.rover.close()
        self.assertFalse(self.rover._thread.is_alive())
        self.assertNotIn("move", self.motors.calls)

    # --- By itself ----------------------------------------------------------

    def test_an_open_page_that_nobody_touches_falls_asleep(self):
        self.set(SLEEP_AFTER=0.9)
        self.rover.touched()
        started, warned = time.monotonic(), None
        while not self.is_asleep():
            self.assertLess(time.monotonic() - started, 2)
            state = self.state()
            self.call("GET", "/frame?after=0")
            warned = warned or state["sleepy"] and time.monotonic() - started
        self.assertGreater(time.monotonic() - started, 0.85)
        self.assertAlmostEqual(warned, 0.5, delta=0.2)  # SLEEP_WARNING seconds before.
        self.assertFalse(self.state()["sleepy"])
        self.wait_for(lambda: self.camera_log == ["on", "off"])

        self.assertEqual(self.call("GET", "/")[0], 200)  # Opening or reloading the page doesn't wake it,
        self.state("?touched=1")  # nor does touching it.
        self.call("GET", "/frame?after=0")
        self.drive(press=9)
        time.sleep(0.1)
        self.assertTrue(self.is_asleep())
        self.assertEqual(self.camera_log, ["on", "off"])

    def test_using_it_keeps_it_awake(self):
        self.set(SLEEP_AFTER=0.6)
        uses = {
            "touching the page": lambda n: self.state("?touched=1"),
            "driving": lambda n: self.drive(seq=n, press=1),
            "turning the camera": lambda n: self.call("POST", "/look", {"pan": n, "tilt": 0}),
            "speaking": lambda n: self.call("POST", "/say", {"text": "Hi"}),
            "another setting": lambda n: self.call("POST", "/auto-stop", {"on": True}),
        }
        for number, (name, use) in enumerate(uses.items()):
            with self.subTest(name):
                self.rover.touched()
                for n in range(8):
                    use(100 * number + n)
                    time.sleep(0.15)
                    self.assertFalse(self.is_asleep())
        self.wait_for(self.is_asleep, 1.5)  # Once that ends, it does fall asleep.
        self.assertEqual(self.motors.calls[-1], "stopped")

    def test_never_falls_asleep_while_the_wheels_turn(self):
        self.set(SLEEP_AFTER=0.3)
        for seq in range(8):
            self.rover.drive(0, 1, 0.2, "t", seq, 1)
            time.sleep(0.1)
            self.assertFalse(self.is_asleep())
        self.motors.fail_stops = 10 ** 6  # Now it can't tell whether they have stopped.
        with self.assertLogs("rover", "ERROR"):
            self.rover.drive(0, 0, 0)
            time.sleep(0.6)
            self.assertFalse(self.is_asleep())
            self.motors.fail_stops = 0
            self.wait_for(self.is_asleep)

    def test_the_pin_shows_while_asleep_and_wakes_nothing(self):
        self.rover.screen = types.SimpleNamespace(problem=None)
        self.rover.sleep()
        self.wait_for(lambda: self.sensor.log == ["off"])
        self.motors.calls.clear()
        servos, touched = self.servos(), self.rover._touched_at
        self.assertIsNone(self.rover.expression())
        self.set(PIN_SHOWN=0.5)
        self.assertEqual(self.call("POST", "/pin", {"show": True}, cookie="")[0], 200)
        look = self.rover.expression()
        self.assertEqual(look["text"], "PIN: " + self.pin.pin)
        eyes = Eyes(0)  # Sleeping eyes would hide the words.
        eyes.next({"mood": "asleep", "gaze": [0, 0]}, 0)
        self.assertEqual(eyes.next(look, 1), look["text"])
        time.sleep(0.6)
        self.assertIsNone(self.rover.expression())  # pi-top's menu comes back.
        self.assertTrue(self.is_asleep())
        self.assertEqual(self.rover._touched_at, touched)
        self.assertEqual((self.camera_log, self.sensor.log, self.said), ([], ["off"], []))
        self.assertNotIn("move", self.motors.calls)
        self.assertEqual(self.servos(), servos)

    def test_falling_asleep_while_the_pin_shows_brings_no_eyes_with_it(self):
        self.set(PIN_SHOWN=0.3)
        self.rover.show_pin(self.pin.pin)
        self.rover.sleep()  # No page is open, so the eyes are off, and stay off.
        time.sleep(0.4)
        self.assertIsNone(self.rover.expression())

    def test_guessing_the_pin_does_not_keep_it_awake(self):
        self.set(SLEEP_AFTER=0.5)
        self.rover.touched()
        for _ in range(4):
            time.sleep(0.15)
            self.call("POST", "/pin", {"pin": "x"}, cookie="")
        self.wait_for(self.is_asleep, 0.5)

    def test_greeting_and_following_keep_it_awake_but_the_button_still_works(self):
        self.set(SLEEP_AFTER=0.6, SLEEP_WARNING=0.2)
        for path in ("/faces/watch", "/faces/follow"):
            with self.subTest(path):
                self.call("POST", path, {"on": True})
                time.sleep(0.9)
                state = self.state()
                self.assertEqual((state["sleep"], state["sleepy"]), ("awake", False))
                self.assertEqual(self.call("POST", "/sleep", {})[0], 200)
                self.assertEqual(self.state()["sleep"], "asleep")
                self.wake()
                self.wait_for(lambda: self.state()["sleep"] == "awake")
                self.call("POST", path, {"on": False})
                self.assertFalse(self.is_asleep())  # The time begins when it is switched off.
                self.wait_for(self.is_asleep)
                self.wake()

    def test_starts_awake_and_sleeps_after_two_minutes(self):
        self.assertEqual(self.rover.state()["sleep"], "awake")
        mock.patch.stopall()
        self.assertEqual(robot.SLEEP_AFTER, 120)
        for seconds, sleepy, asleep in ((100, False, False), (115, True, False), (121, None, True)):
            self.rover._touched_at = time.monotonic() - seconds
            if asleep:
                self.wait_for(self.is_asleep)
            else:
                time.sleep(0.3)
                self.assertEqual((self.state()["sleep"], self.state()["sleepy"]), ("awake", sleepy))

    # --- Waking up ----------------------------------------------------------

    def test_a_finger_held_since_before_must_press_again(self):
        self.drive(seq=1, press=5)
        self.wait_for(lambda: "move" in self.motors.calls)
        self.rover.sleep()
        self.motors.calls.clear()
        self.drive(seq=2, press=5)
        self.drive(seq=1, press=1, client="phone")  # Pressed while it was asleep.
        self.wake()
        self.wait_for(lambda: self.state()["sleep"] == "awake")
        for seq in range(3, 8):
            self.assertEqual(self.drive(seq=seq, press=5), (200, {"ok": True, "timed_out": True}))
            self.assertEqual(self.drive(seq=seq, press=1, client="phone")[1]["timed_out"], True)
            time.sleep(0.05)
        self.assertNotIn("move", self.motors.calls)
        self.assertEqual(self.drive(seq=9, press=6), (200, {"ok": True, "timed_out": False}))
        self.wait_for(lambda: "move" in self.motors.calls)

    def test_wheels_wait_for_the_distance_sensor(self):
        self.rover.sleep()
        self.wait_for(lambda: self.sensor.log == ["off"])
        time.sleep(0.05)
        reads = self.sensor.reads
        time.sleep(0.2)
        self.assertEqual(self.sensor.reads, reads)  # Really off, not just unread.
        self.sensor.can_start.clear()
        self.wake()
        for press in range(2, 5):
            self.assertEqual(self.drive(seq=press, press=press)[1]["timed_out"], True)
            self.assertEqual(self.state()["sleep"], "waking")
            time.sleep(0.1)
        self.assertNotIn("move", self.motors.calls)
        self.assertEqual(self.drive(0, seq=5, press=5)[0], 200)
        self.sensor.can_start.set()
        self.wait_for(lambda: self.state()["sleep"] == "awake")
        self.assertEqual(self.sensor.log, ["off", "on"])
        self.assertEqual(self.drive(seq=6, press=4)[1]["timed_out"], True)  # From while it was waking.
        self.assertNotIn("move", self.motors.calls)
        self.drive(seq=7, press=6)
        self.wait_for(lambda: "move" in self.motors.calls)

    def test_a_reading_from_before_the_sleep_is_never_used(self):
        self.assertTrue(self.state()["distance_seen"])
        self.sensor.can_read.clear()  # A reading of 1 m is on its way, slowly.
        reads = self.sensor.reads
        self.wait_for(lambda: self.sensor.reads > reads or self.rover.distance.answered)
        time.sleep(0.05)
        self.rover.sleep()
        state = self.state()
        self.assertEqual((state["distance"], state["distance_seen"]), (None, False))
        self.sensor.level = None  # Since then, there is nothing to see.
        self.sensor.can_read.set()
        time.sleep(0.05)
        self.wake()
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            state = self.state()
            self.assertEqual((state["distance"], state["distance_seen"]), (None, False))
        self.assertEqual(state["sleep"], "awake")
        self.sensor.level = 0.05  # Auto-stop works again as soon as it sees something.
        self.wait_for(lambda: self.state()["distance_seen"])
        self.motors.calls.clear()
        self.drive(seq=1, press=1)
        self.wait_for(lambda: self.state()["blocked"])
        self.assertNotIn("move", self.motors.calls)

    def test_a_broken_sensor_does_not_keep_it_asleep(self):
        self.set(SENSOR_START=0.5, SENSOR_RETRY=0.1)
        for kind in ("fails to start", "never starts", "fails to read", "never reads"):
            with self.subTest(kind):
                self.rover.sleep()
                self.wait_for(lambda: self.sensor.log[-1:] == ["off"])
                read = self.rover.distance._read
                if kind == "fails to start":
                    self.sensor.broken = "no sensor"
                elif kind == "never starts":
                    self.sensor.can_start.clear()
                elif kind == "fails to read":
                    self.rover.distance._read = mock.Mock(side_effect=OSError("no echo"))
                else:
                    self.sensor.can_read.clear()
                started = time.monotonic()
                logs = self.assertLogs("rover", "ERROR") if "fails" in kind else mock.MagicMock()
                with logs:
                    self.wake()
                    self.wait_for(lambda: self.state()["sleep"] == "awake", 1)
                    self.assertGreater(time.monotonic() - started, 0 if "fails" in kind else 0.45)
                    state = self.state()
                    self.assertIn("distance", state["problems"])
                    self.assertFalse(state["distance_seen"])
                    self.motors.calls.clear()
                    self.drive(seq=int(started * 1000), press=int(started * 1000))
                    self.wait_for(lambda: "move" in self.motors.calls)
                self.sensor.broken, self.rover.distance._read = None, read
                self.sensor.can_start.set()
                self.sensor.can_read.set()
                self.wait_for(lambda: self.state()["distance"] == 1.0)  # It recovers by itself.
                self.assertNotIn("distance", self.state()["problems"])

    def test_works_without_any_parts(self):
        rover = Rover(problems={"distance": "unplugged"})
        rover.start()
        self.addCleanup(rover.close)
        rover.sleep()
        self.assertEqual(rover.state()["sleep"], "asleep")
        rover.wake(rover.state()["sleep_number"])
        self.assertEqual(rover.state()["sleep"], "awake")
        self.assertEqual(rover.state()["problems"], {"distance": "unplugged"})

    def test_an_old_request_to_wake_cannot_end_a_newer_sleep(self):
        self.rover.sleep()
        old = self.state()["sleep_number"]
        self.wake()
        self.rover.sleep()
        self.assertEqual(self.call("POST", "/wake", {"sleep": old})[0], 503)
        self.assertEqual(self.call("POST", "/wake", {})[0], 400)
        self.assertEqual(self.call("GET", "/wake")[0], 404)  # A link can't do it.
        self.assertTrue(self.is_asleep())
        self.wake()
        self.assertFalse(self.is_asleep())

    def test_sleeping_and_waking_quickly_ends_in_the_right_state(self):
        for _ in range(10):
            self.rover.sleep()
            self.rover.wake(self.rover.state()["sleep_number"])
        self.wait_for(lambda: self.state()["sleep"] == "awake")
        self.wait_for(lambda: self.sensor.log[-1:] == ["on"])
        self.assertNotIn(("on", "on"), list(zip(self.sensor.log, self.sensor.log[1:])))  # Never two at once.
        self.assertEqual(self.call("GET", "/frame?after=0")[0], 200)
        reads = self.sensor.reads
        time.sleep(0.4)
        self.assertLess(self.sensor.reads - reads, 25)  # Only one is reading, every 0.02 s.
        self.assertNotIn("move", self.motors.calls)

    def test_new_requests_need_the_pin(self):
        self.assertEqual(self.call("POST", "/sleep", {}, cookie="wrong")[0], 401)
        self.assertEqual(self.state()["sleep"], "awake")
        self.rover.sleep()
        number = self.state()["sleep_number"]
        self.assertEqual(self.call("POST", "/wake", {"sleep": number}, cookie="wrong")[0], 401)
        self.assertTrue(self.is_asleep())

    # --- The eyes -----------------------------------------------------------

    def test_the_eyes_are_asked_for_each_look_once(self):
        self.set(EYES_ASLEEP=0.5, EYES_WAKING=0.5)
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            copy = ("import sys; f = open(sys.argv[1], 'a')\n"
                    "for line in sys.stdin: f.write(line); f.flush()\nf.write('end\\n')")

            def lines():
                return [line if line == "end" else json.loads(line)
                        for line in (out.read_text().splitlines() if out.exists() else [])]

            wanted = [True]
            Face(lambda: self.rover.expression() if wanted[0] else None, (sys.executable, "-c", copy, str(out)))
            awake = {"mood": "normal", "text": None, "gaze": [0, 0]}
            asleep, waking = dict(awake, mood="asleep"), dict(awake, waking=True)
            self.rover.sleep()  # No page is open, so the eyes are off, and stay off.
            time.sleep(0.4)
            self.assertEqual(lines(), [])
            self.wake()
            self.wait_for(lambda: lines() == [waking, awake], 4)
            self.rover.used()
            started = time.monotonic()
            self.rover.sleep()
            self.wait_for(lambda: lines()[-1] == "end", 4)  # Now pi-top's menu comes back.
            self.assertGreater(time.monotonic() - started, 0.4)
            self.assertEqual(lines()[2:], [asleep, "end"])
            self.state()  # An open page doesn't bring them back.
            time.sleep(0.3)
            self.assertEqual(len(lines()), 4)
            self.wake()
            self.wait_for(lambda: lines()[4:] == [waking, awake], 4)
            self.rover.say("Beep")  # Typed words still show once awake.
            self.wait_for(lambda: lines()[-1]["text"] == "Beep")
            wanted[0] = False
            self.wait_for(lambda: lines()[-1] == "end", 4)


class DistanceSensorTest(unittest.TestCase):
    """With a stand-in for pi-top's library that, like the real one, has one owner for each pin."""

    def setUp(self):
        self.open = opened = []

        class UltrasonicSensor:
            def __init__(self, port, queue_len, max_distance):
                if opened:
                    raise RuntimeError("pin already in use")
                opened.append(self)
                self.port = port

            @property
            def distance(self):
                if self not in opened:
                    raise RuntimeError("closed")
                return 0.456

            def close(self):
                opened.remove(self)

        library = types.ModuleType("pitop")
        library.UltrasonicSensor = UltrasonicSensor
        patch = mock.patch.dict(sys.modules, pitop=library)
        patch.start()
        self.addCleanup(patch.stop)

    def test_closed_and_made_again(self):
        sensor = DistanceSensor()
        first, = self.open
        self.assertEqual(sensor.read(), 0.46)
        sensor.stop()
        self.assertEqual(self.open, [])
        sensor.stop()  # Twice does no harm.
        sensor.start()
        self.assertIsNot(self.open[0], first)
        self.assertEqual(sensor.read(), 0.46)

    def test_left_open_on_analogue_ports(self):
        with mock.patch.object(robot, "DISTANCE_PORT", "A1"):
            sensor = DistanceSensor()
            before = list(self.open)
            sensor.stop()
            sensor.start()
            self.assertEqual(self.open, before)
            self.assertEqual(sensor.read(), 0.46)


class EyesTest(unittest.TestCase):
    """What the eyes do, without a screen. The pictures come at the same rate as on the robot."""

    AWAKE = {"mood": "normal", "text": None, "gaze": [0, 0]}
    ASLEEP = dict(AWAKE, mood="asleep")
    WAKING = dict(AWAKE, waking=True)

    def play(self, *looks):
        """looks: (seconds, look), one after another. Gives the pictures for each."""
        eyes, now, shown = Eyes(0.0), 0.0, []
        for seconds, look in looks:
            shown.append([])
            for _ in range(round(seconds / 0.07)):
                shown[-1].append(eyes.next(look, now))
                now += 0.07
        return shown

    def assert_smooth(self, pictures, most=0.55):
        lids = [picture["lid"] for picture in pictures]
        self.assertLess(max(abs(b - a) for a, b in zip(lids, lids[1:])), most, lids)

    def test_falling_asleep(self):
        awake, asleep = self.play((1, self.AWAKE), (10, self.ASLEEP))
        self.assert_smooth(awake[-1:] + asleep)
        lids = [picture["lid"] for picture in asleep]
        self.assertGreater(lids[0], 0.9)
        self.assertGreater(max(lids[40:50]), 0.3)  # One slow blink on the way,
        self.assertEqual(set(lids[-70:]), {0})  # then shut for good.
        self.assertFalse(any(picture["snores"] for picture in asleep[:int(SNORES[0] / 0.07)]))
        self.assertEqual(max(len(picture["snores"]) for picture in asleep), 2)

    def test_waking_up(self):
        waking, = self.play((AWAKE + 1, self.WAKING))
        lids = [picture["lid"] for picture in waking]
        opened = int(OPENED / 0.07)
        self.assertEqual(lids[0], 0)  # Shut when the eyes start, however long that took.
        self.assertEqual(lids[:opened], sorted(lids[:opened]))
        self.assertGreater(lids[opened], 0.95)
        blinks = sum(a >= 0.5 > b for a, b in zip(lids[opened:], lids[opened + 1:]))
        self.assertGreaterEqual(blinks, 2)
        across = [picture["gaze"][0] for picture in waking]
        self.assertLess(across.index(min(across)), across.index(max(across)))  # Left, then right.
        self.assertTrue(min(across) < -0.8 and max(across) > 0.8)
        self.assertGreater(max(picture.get("wide", 0) for picture in waking), 0.9)
        self.assertEqual(waking[-1]["mood"], "normal")  # And then as usual.

    def test_waking_plays_once_and_only_after_a_sleep(self):
        awake, = self.play((8, self.AWAKE))
        self.assertNotIn("sleepy", [picture["mood"] for picture in awake])
        waking, awake = self.play((AWAKE + 3, self.WAKING), (3, self.AWAKE))
        moods = [picture["mood"] for picture in waking + awake]
        self.assertEqual(moods, sorted(moods, reverse=True))  # "sleepy", then "normal".

    def test_changing_over_part_way(self):
        for before in (0.7, 1.5, 2.5, 3.3, 6):
            awake, asleep, waking = self.play((1, self.AWAKE), (before, self.ASLEEP), (3, self.WAKING))
            with self.subTest("woken", after=before):
                self.assert_smooth(awake[-1:] + asleep + waking)
                self.assertGreaterEqual(waking[0]["lid"], asleep[-1]["lid"] - 0.01)
        for before in (0.7, 2.2, 4, 6.2):
            waking, asleep = self.play((before, self.WAKING), (5.5, self.ASLEEP))
            with self.subTest("put to sleep", after=before):
                self.assert_smooth(waking + asleep)
                self.assertEqual(asleep[-1]["lid"], 0)

    def test_words_and_greetings_show_once_the_eyes_are_open(self):
        for look, shown in ((dict(self.WAKING, text="Beep"), "Beep"), (dict(self.WAKING, mood="happy"), "happy")):
            pictures = self.play((1, self.WAKING), (2, look))[1]
            said = [picture if isinstance(picture, str) else picture["mood"] for picture in pictures]
            first = said.index(shown)
            self.assertAlmostEqual(1 + first * 0.07, OPENED, delta=0.15)
            self.assertEqual(set(said[:first]), {"sleepy"})
            self.assertEqual(set(said[first:]), {shown})
        self.assertEqual(self.play((1, dict(self.AWAKE, text="Beep")))[0][0], "Beep")

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
    def test_drawing(self):
        asleep, waking = self.play((10, self.ASLEEP), (AWAKE, self.WAKING))
        pictures = [draw(**picture) for picture in asleep + waking]
        for picture in pictures:
            self.assertEqual((picture.size, picture.mode), ((128, 64), "1"))
            box = picture.getbbox()
            self.assertTrue(box[0] > 0 and box[1] > 0 and box[2] < 128 and box[3] < 64, box)
        self.assertGreater(len({picture.tobytes() for picture in pictures}), 60)
        # Fully open, sleepy eyes are the ordinary ones, so nothing jumps when they take over.
        self.assertEqual(draw("sleepy").tobytes(), draw("normal").tobytes())
        self.assertEqual(draw("sleepy", wide=1).tobytes(), draw("surprised").tobytes())


if __name__ == "__main__":
    unittest.main()
