"""Run with: python3 -m unittest -v   (no robot needed)"""

import base64
import http.client
import importlib.util
import json
import math
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import xml.etree.ElementTree as ET
import zlib
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

from rover import simulator
from rover.face import Face, draw
from rover.faces import FaceError, Greeter
from rover.pin import WRONG_TRIES, Pin
from rover.robot import DRIVE_TIMEOUT, GUIDE, PAN_LIMIT, SERVO_SCALE, STOPPED, BusyError, CameraFeed, Gauge, Rover, power_off
from rover.server import is_home_address, main, make_server


def during_write(change):
    """Let a test delay or interrupt the write to a real temporary file."""
    create = tempfile.NamedTemporaryFile

    def open_file(*args, **kwargs):
        file = create(*args, **kwargs)
        write = file.write
        file.write = lambda contents: change(write, contents)
        return file

    return mock.patch.object(tempfile, "NamedTemporaryFile", open_file)


class RecordingDrive(simulator.Drive):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.threads = set()
        self.fail_move = False
        self.fail_stops = 0
        self.can_move = threading.Event()
        self.can_move.set()
        self.can_stop = threading.Event()
        self.can_stop.set()

    def robot_move(self, linear_speed, angular_speed):
        self.threads.add(threading.current_thread())
        self.calls.append("move")
        self.can_move.wait(2)
        if self.fail_move:
            raise OSError("loose cable")

    def stop(self):
        self.threads.add(threading.current_thread())
        self.calls.append("stop")
        self.can_stop.wait(2)
        if self.fail_stops:
            self.fail_stops -= 1
            raise OSError("can't stop")
        self.calls.append("stopped")


class MotorTest(unittest.TestCase):
    def setUp(self):
        self.motors = RecordingDrive()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rover = Rover(drive=self.motors, guide_file=Path(folder.name) / "guide.json")
        self.rover.start()
        self.addCleanup(self.rover.close)
        self.addCleanup(self.motors.can_stop.set)
        self.addCleanup(self.motors.can_move.set)
        self.wait_for(self.rover._wheels_stopped)
        self.motors.calls.clear()

    def wait_for(self, check):
        end = time.monotonic() + 1
        while not check() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(check(), self.motors.calls)

    def test_stop_and_new_settings_during_slow_save(self):
        started, release = threading.Event(), threading.Event()

        def slow_write(write, contents):
            if not started.is_set():
                started.set()
                release.wait(2)
            return write(contents)

        newer = dict(GUIDE, tilt=12)
        first = threading.Thread(target=self.rover.set_guide, kwargs=GUIDE)
        second = threading.Thread(target=self.rover.set_guide, kwargs=newer)
        self.rover.drive(0, 1, 0.2)
        self.wait_for(lambda: "move" in self.motors.calls)
        with during_write(slow_write):
            first.start()
            try:
                self.assertTrue(started.wait(1))
                second.start()
                self.rover.drive(0, 0, 0.2)
                self.wait_for(lambda: "stopped" in self.motors.calls)
                self.assertTrue(first.is_alive(), "Stop waited for the save")
                self.wait_for(lambda: self.rover._guide == newer)
            finally:
                release.set()
                first.join()
                if second.ident:
                    second.join()
        self.assertEqual(json.loads(self.rover._guide_file.read_text()), newer)

    def test_failed_move_ends_the_press_and_retries_stop_first(self):
        self.motors.fail_move = True
        self.motors.fail_stops = 2
        self.motors.can_stop.clear()
        with self.assertLogs("rover", "ERROR"):
            self.rover.drive(0, 1, 0.2, "ipad", 1, 1)
            self.wait_for(lambda: "stop" in self.motors.calls)
            self.assertEqual(self.rover._wanted_drive, STOPPED)
            self.assertFalse(self.rover.drive(0, 1, 0.2, "phone", 1, 1))
            self.motors.can_stop.set()
            self.wait_for(self.rover._wheels_stopped)
        self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", 2, 1))
        self.assertFalse(self.rover.drive(0, 1, 0.2, "phone", 2, 1))
        time.sleep(0.15)
        self.assertEqual(self.motors.calls, ["move", "stop", "stop", "stop", "stopped"])
        self.assertIn("drive", self.rover.state()["problems"])
        self.motors.fail_move = False
        self.assertTrue(self.rover.drive(0, 1, 0.2, "ipad", 3, 2))
        self.wait_for(lambda: "drive" not in self.rover.state()["problems"])
        self.assertEqual(self.motors.calls[-1], "move")
        self.rover.close()
        self.assertEqual(self.motors.calls[-1], "stopped")
        self.assertEqual(self.motors.threads, {self.rover._thread})

    def test_unconfirmed_stop_keeps_the_pi_on(self):
        self.rover.power_off = mock.Mock()
        self.rover.drive(0, 1, 0.2)
        self.wait_for(lambda: "move" in self.motors.calls)
        self.motors.can_stop.clear()
        with self.assertRaisesRegex(BusyError, "wheels"):
            self.rover.turn_off()
        self.rover.power_off.assert_not_called()
        self.assertFalse(self.rover.drive(0, 1, 0.2))
        self.motors.can_stop.set()
        self.wait_for(self.rover._wheels_stopped)
        self.assertTrue(self.rover.drive(0, 1, 0.2))

    def test_turning_off_during_a_move_waits_for_the_stop_to_finish(self):
        self.motors.can_move.clear()
        self.motors.can_stop.clear()
        self.rover.drive(0, 1, 0.2, "ipad", 1, 1)
        self.wait_for(lambda: "move" in self.motors.calls)
        self.rover.power_off = lambda: self.motors.calls.append("power off")
        request = threading.Thread(target=self.rover.turn_off)
        request.start()
        self.addCleanup(request.join, 2)
        self.wait_for(lambda: self.rover.state()["turning_off"])
        self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", 2, 1))
        self.motors.can_move.set()
        self.wait_for(lambda: "stop" in self.motors.calls)
        self.assertFalse(self.rover.drive(0, 1, 0.2, "phone", 1, 1))
        self.motors.can_stop.set()
        request.join(1)
        self.assertEqual(self.motors.calls, ["move", "stop", "stopped", "power off"])

    def test_close_retries_a_failed_stop(self):
        self.motors.fail_stops = 1
        with self.assertLogs("rover", "ERROR"):
            self.rover.close()
        self.assertEqual(self.motors.calls, ["stop", "stop", "stopped"])
        self.assertEqual(self.motors.threads, {self.rover._thread})

    def test_driving_after_power_off_fails(self):
        self.rover.power_off = lambda: power_off(self.rover._power_off_failed)
        for press, failure in enumerate((1, OSError("failed to run")), 1):
            with self.subTest(failure=failure), mock.patch("rover.robot.subprocess.run") as run, \
                    mock.patch("rover.robot.threading.Timer") as timer, self.assertLogs("rover", "ERROR"):
                run.return_value.returncode = 0
                self.rover.turn_off()
                self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", 3 * press, press))
                if isinstance(failure, Exception):
                    run.side_effect = failure
                else:
                    run.return_value.returncode = failure
                timer.call_args[0][1]()
                self.assertFalse(self.rover.state()["turning_off"])
                self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", 3 * press + 1, press))
                self.motors.calls.clear()
                self.assertTrue(self.rover.drive(0, 1, 0.2, "ipad", 3 * press + 2, press + 1))
                self.wait_for(lambda: "move" in self.motors.calls)


class SpeedTest(unittest.TestCase):
    def test_stepped_wheels(self):
        # The two wheels can cross their 2 cm marks at different times.
        for setting, kph, mph in ((0.2, 0.3, 0.2), (0.35, 0.5, 0.3), (0.6, 0.9, 0.6)):
            with self.subTest(setting=setting), mock.patch("time.monotonic") as clock:
                clock.return_value = 0
                drive = simulator.Drive()
                rover = Rover(drive=drive)
                rover._apply_drive()
                drive.right_motor._travelled = 0.009
                rover._track()
                rover.drive(0, 1, setting)
                rover._apply_drive()
                for tick in range(1, 101):
                    clock.return_value = tick * 0.05
                    rover._track()
                    if tick >= 30:
                        speed = rover.state()["speed"]
                        self.assertAlmostEqual(speed, setting * drive.max_motor_speed, delta=0.01)
                        self.assertEqual(round(speed * 3.6, 1), kph)
                        self.assertEqual(round(speed * 3600 / 1609.344, 1), mph)
                rover.drive(0, 0, setting)
                rover._apply_drive()
                rover._track()
                self.assertEqual(rover.state()["speed"], 0)

    def test_missing_and_faulty_wheels(self):
        self.assertIsNone(Rover().state()["speed"])
        drive = simulator.Drive()
        rover = Rover(drive=drive)
        rover._apply_drive()
        rover._track()
        self.assertEqual(rover.state()["speed"], 0)
        with mock.patch.object(simulator.Motor, "distance", new_callable=mock.PropertyMock,
                               side_effect=OSError("loose cable")), self.assertLogs("rover", "ERROR"):
            rover._step("map", rover._track)
            self.assertIsNone(rover.state()["speed"])
        rover._step("map", rover._track)
        self.assertEqual(rover.state()["speed"], 0)


class RoverTest(unittest.TestCase):
    def setUp(self):
        self.rover = simulator.connect()
        self.motors = self.rover._drive
        self.rover.start()
        self.addCleanup(self.rover.close)

    def speeds(self):
        return self.motors.left_motor._speed, self.motors.right_motor._speed

    def test_directions(self):
        for x, y, left, right in ((0, 1, 1, 1), (0, -1, -1, -1), (-1, 0, -1, 1), (1, 0, 1, -1)):
            self.rover.drive(x, y, 0.2)
            time.sleep(0.25)
            speeds = self.speeds()
            self.assertEqual([math.copysign(1, s) for s in speeds], [left, right], (x, y))
            self.assertTrue(all(abs(s) > 0.01 for s in speeds))

    def test_stops_when_the_tablet_goes_quiet(self):
        self.rover.drive(0, 1, 0.2)
        time.sleep(DRIVE_TIMEOUT / 2)
        self.assertNotEqual(self.speeds(), (0, 0))
        time.sleep(DRIVE_TIMEOUT / 2 + 0.3)
        self.assertEqual(self.speeds(), (0, 0))

    def test_late_go_cannot_undo_a_stop(self):
        self.rover.drive(0, 1, 0.2, "ipad", 1)
        self.rover.drive(0, 0, 0.2, "ipad", 3)
        self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", 2))
        time.sleep(0.25)
        self.assertEqual(self.speeds(), (0, 0))

    def test_late_go_from_a_timed_out_press_is_ignored(self):
        self.assertTrue(self.rover.drive(0, 1, 0.2, "ipad", 1, press=1))
        self.assertFalse(self.rover.timed_out("ipad", 1))
        time.sleep(DRIVE_TIMEOUT + 0.3)
        self.assertEqual(self.speeds(), (0, 0))
        for seq in (2, 3):  # Sent while the finger was still down, but held up on the way.
            self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", seq, press=1))
            self.assertTrue(self.rover.timed_out("ipad", 1))
            time.sleep(0.15)
            self.assertEqual(self.speeds(), (0, 0))

        self.assertTrue(self.rover.drive(0, 0, 0.2, "ipad", 4, press=1))  # A stop doesn't revive it.
        self.assertFalse(self.rover.drive(0, 1, 0.2, "ipad", 5, press=1))
        self.assertTrue(self.rover.drive(0, 1, 0.2, "ipad", 6, press=2))  # A new press drives again,
        self.assertFalse(self.rover.timed_out("ipad", 2))
        time.sleep(0.2)
        self.assertGreater(min(self.speeds()), 0)
        self.assertFalse(self.rover.drive(0, -1, 0.2, "ipad", 7, press=1))  # and the old one stays over.
        time.sleep(0.2)
        self.assertGreater(min(self.speeds()), 0)

    def test_resting_in_the_middle_keeps_a_press_going(self):
        for seq in range(8):  # Longer than DRIVE_TIMEOUT.
            self.assertTrue(self.rover.drive(0, 0, 0.2, "ipad", seq, press=1))
            time.sleep(0.1)
        self.assertTrue(self.rover.drive(0, 1, 0.2, "ipad", 8, press=1))
        time.sleep(0.2)
        self.assertGreater(min(self.speeds()), 0)

    def test_a_stop_is_always_obeyed(self):
        for name, client, seq, press in (
                ("newest", "ipad", 20, 5), ("arrived late", "ipad", 3, 5), ("from an old press", "ipad", 4, 1),
                ("from another page", "phone", 1, 1), ("without numbers", "", None, None)):
            with self.subTest(name):
                self.rover._pages.clear()
                self.assertTrue(self.rover.drive(0, 1, 0.2, "ipad", 10, press=5))
                time.sleep(0.15)
                self.assertNotEqual(self.speeds(), (0, 0))
                self.assertTrue(self.rover.drive(0, 0, 0.2, client, seq, press=press))
                time.sleep(0.25)  # Well before it would time out.
                self.assertEqual(self.speeds(), (0, 0))

    def test_failed_stop_is_retried(self):
        self.rover.drive(0, 1, 0.2)
        time.sleep(0.2)
        real_stop, calls = self.motors.stop, []

        def flaky_stop():
            calls.append(1)
            if len(calls) < 3:
                raise OSError("loose cable")
            real_stop()

        self.motors.stop = flaky_stop
        with self.assertLogs("rover", "ERROR"):
            self.rover.drive(0, 0, 0.2)
            time.sleep(0.5)
        self.assertEqual(self.speeds(), (0, 0))
        self.assertNotIn("drive", self.rover.state()["problems"])

    def test_closing_stops_the_motors(self):
        self.rover.drive(0, 1, 0.2)
        time.sleep(0.2)
        self.rover.close()
        self.assertEqual(self.speeds(), (0, 0))

    def test_map_follows_the_wheels(self):
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            self.rover.drive(0, 1, 0.6)
            time.sleep(0.1)
        time.sleep(1.2)
        x, y, heading = self.rover.state()["pose"]
        self.assertAlmostEqual(x, self.motors.left_motor.exact, delta=0.04)
        self.assertGreater(x, 0.3)
        self.assertAlmostEqual(y, 0, delta=0.04)
        self.assertAlmostEqual(heading, 0, delta=0.05)
        self.assertGreater(len(self.rover.state()["trail"]), 5)

        while time.monotonic() < end + 2.2:
            self.rover.drive(-1, 0, 0.2)
            time.sleep(0.1)
        self.assertGreater(self.rover.state()["pose"][2], 0.2)  # Left is positive.

    def hold(self, x, y, speed, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.rover.drive(x, y, speed)
            time.sleep(0.05)

    def test_speed_follows_the_wheels(self):
        self.hold(0, -1, 0.6, 1.5)
        self.assertAlmostEqual(self.rover.state()["speed"], -0.2502, delta=0.01)
        self.hold(1, 0, 0.6, 0.5)
        self.assertEqual(self.rover.state()["speed"], 0)
        self.rover.distance = mock.Mock(level=0.16)
        self.hold(0, 1, 0.6, 0.3)
        self.assertTrue(self.rover.state()["blocked"])
        self.assertEqual(self.rover.state()["speed"], 0)
        self.rover.distance.level = 1.0
        with mock.patch.object(simulator.Motor, "distance", 0.0):
            self.hold(0, 1, 0.6, 1.5)
            self.assertGreater(min(self.speeds()), 0)
            self.assertEqual(self.rover.state()["speed"], 0)

    def test_auto_stop(self):
        class Sensor:
            level = 0.16

        self.rover.distance = sensor = Sensor()
        self.assertTrue(self.rover.auto_stop)  # On without being asked.
        self.hold(0, 1, 0.2, 0.3)
        self.assertEqual(self.speeds(), (0, 0))
        self.assertTrue(self.rover.state()["blocked"])

        sensor.level = None  # Gone quiet while blocked: keep holding.
        self.hold(0, 1, 0.2, 0.3)
        self.assertEqual(self.speeds(), (0, 0))

        self.hold(0, -1, 0.2, 0.3)  # Reversing works,
        self.assertLess(max(self.speeds()), 0)
        sensor.level = 0.16
        self.hold(1, 1, 0.2, 0.3)  # and forward-right only turns.
        left, right = self.speeds()
        self.assertGreater(left, 0)
        self.assertAlmostEqual(left, -right)

        self.rover.auto_stop = False
        self.hold(0, 1, 0.2, 0.3)
        self.assertGreater(min(self.speeds()), 0)
        self.rover.auto_stop = True  # Switched on while already moving.
        self.hold(0, 1, 0.2, 0.3)
        self.assertEqual(self.speeds(), (0, 0))
        sensor.level = 1.0
        self.hold(0, 1, 0.2, 0.3)
        self.assertGreater(min(self.speeds()), 0)

    def test_auto_stop_leaves_a_gap_at_every_speed(self):
        for speed in (0.2, 0.6):
            self.rover._pose = (1.55 if speed == 0.2 else 1.2, 0.0, 0.0)  # A post is 2 m along.
            time.sleep(0.25)
            self.hold(0, 1, speed, 2.2)
            self.assertEqual(self.speeds(), (0, 0))
            self.assertGreaterEqual(self.rover.state()["distance"], 0.15)
            self.assertLessEqual(self.rover.state()["distance"], 0.36)

    def test_objects_on_the_map(self):
        class Sensor:
            level = 1.0

        def objects():
            time.sleep(0.4)
            return self.rover.state()["objects"]

        self.rover.distance = sensor = Sensor()
        self.rover._pose = (0.5, 0.0, 0.0)
        self.assertEqual(objects(), [[1.6, 0.0]])
        self.rover._pose = (0.5, 0.0, math.pi / 2)  # Turned left: the first one is remembered.
        self.assertEqual(objects(), [[1.6, 0.0], [0.5, 1.1]])
        known = self.rover.state()["objects_id"]
        self.assertIsNone(self.rover.state(objects_id=known)["objects"])  # Nothing new to send.

        sensor.level = 1.4  # It can now see through where that was.
        self.assertEqual(objects(), [[1.6, 0.0], [0.5, 1.5]])
        sensor.level = 1.8  # Too far away to place on the map.
        self.assertEqual(objects(), [[1.6, 0.0]])
        self.rover._pose = (0.5, 0.0, 0.0)
        sensor.level = None  # One missed echo rubs nothing out, but silence does.
        self.assertIn([1.6, 0.0], objects())
        time.sleep(1.0)
        self.assertNotIn([1.6, 0.0], objects())

        sensor.level = 0.5
        self.assertTrue(objects())
        sensor.level = None
        self.rover.reset_map()
        self.assertEqual(self.rover.state()["objects"], [])

    def test_camera_mount_directions_and_limits(self):
        self.rover.look(500, 20)
        time.sleep(1.0)
        servos = self.rover._pan_tilt
        self.assertAlmostEqual(servos.pan_servo.target_angle, PAN_LIMIT / SERVO_SCALE)
        self.assertAlmostEqual(servos.tilt_servo.target_angle, -20 / SERVO_SCALE)

    def test_tilt_always_finishes_upwards(self):
        def path(tilt):
            seen = []
            self.rover.look(0, tilt)
            end = time.monotonic() + 1.2
            while time.monotonic() < end:
                angle = round(-self.rover._pan_tilt.tilt_servo.target_angle * SERVO_SCALE)
                if not seen or seen[-1] != angle:
                    seen.append(angle)
                time.sleep(0.01)
            return seen

        path(0)
        self.assertEqual(path(20)[-1:], [20])  # Going up needs nothing extra.
        self.assertEqual(path(5)[-3:], [5, -5, 5])
        self.assertEqual(path(-39)[-1], -39)  # Never dips past the limit.
        self.assertGreaterEqual(min(path(-35)), -39)


class MissingPartsTest(unittest.TestCase):
    def test_works_with_nothing_plugged_in(self):
        rover = Rover(problems={"drive": "unplugged"})
        rover.start()
        self.addCleanup(rover.close)
        rover.drive(0, 1, 1)
        rover.look(10, 10)
        rover.say("hello")
        time.sleep(0.2)
        self.assertEqual(rover.state()["problems"], {"drive": "unplugged"})

    def test_gauge(self):
        readings = [None, 0.0, OSError("no answer"), 88]

        def read():
            reading = readings.pop(0) if len(readings) > 1 else readings[0]
            if isinstance(reading, Exception):
                raise reading
            return reading

        with self.assertLogs("rover", "ERROR"):
            gauge = Gauge("battery", read, every=0.1)
            time.sleep(0.05)
            self.assertIsNone(gauge.level)
            self.assertFalse(gauge.seen)
            self.assertIsNone(gauge.problem)
            time.sleep(0.1)
            self.assertEqual(gauge.level, 0.0)
            self.assertTrue(gauge.seen)
            self.assertIsNone(gauge.problem)
            time.sleep(0.1)
            self.assertIsNone(gauge.level)
            self.assertEqual(gauge.problem, "no answer")
        time.sleep(0.1)
        self.assertEqual(gauge.level, 88)
        self.assertIsNone(gauge.problem)

    def test_failing_gauges_appear_in_state_problems_and_clear(self):
        distance_now = [0.5]
        battery_now = [{"percent": 75, "charging": False}]

        def read(box):
            value = box[0]
            if isinstance(value, Exception):
                raise value
            return value

        rover = Rover(
            distance=Gauge("distance", lambda: read(distance_now), every=0.05),
            battery=Gauge("battery", lambda: read(battery_now), every=0.05),
        )

        def wait_for(check):
            end = time.monotonic() + 3
            while not check(rover.state()) and time.monotonic() < end:
                time.sleep(0.01)

        wait_for(lambda state: state["distance"] is not None and state["battery"] is not None)
        self.assertNotIn("distance", rover.state()["problems"])
        self.assertNotIn("battery", rover.state()["problems"])

        with self.assertLogs("rover", "ERROR"):
            distance_now[0] = OSError("sensor unplugged")
            battery_now[0] = OSError("battery quiet")
            wait_for(lambda state: {"distance", "battery"} <= set(state["problems"]))
            state = rover.state()
            self.assertEqual(state["problems"]["distance"], "sensor unplugged")
            self.assertEqual(state["problems"]["battery"], "battery quiet")
            self.assertIsNone(state["distance"])
            self.assertIsNone(state["battery"])

        distance_now[0] = 0.6
        battery_now[0] = {"percent": 74, "charging": False}
        wait_for(lambda state: state["distance"] == 0.6 and (state["battery"] or {}).get("percent") == 74)
        state = rover.state()
        self.assertNotIn("distance", state["problems"])
        self.assertNotIn("battery", state["problems"])
        self.assertEqual(state["distance"], 0.6)
        self.assertEqual(state["battery"]["percent"], 74)

    def test_distance_seen_tells_never_seen_from_working(self):
        self.assertFalse(Rover().state()["distance_seen"])

        reading = [None]
        rover = Rover(distance=Gauge("distance", lambda: reading[0], every=0.05))
        time.sleep(0.1)
        state = rover.state()
        self.assertIsNone(state["distance"])
        self.assertFalse(state["distance_seen"])
        self.assertNotIn("distance", state["problems"])

        reading[0] = 0.45
        time.sleep(0.1)
        state = rover.state()
        self.assertEqual(state["distance"], 0.45)
        self.assertTrue(state["distance_seen"])

        reading[0] = None  # Clear room again: still known to work.
        time.sleep(0.1)
        state = rover.state()
        self.assertIsNone(state["distance"])
        self.assertTrue(state["distance_seen"])

        practice = simulator.connect()
        time.sleep(0.2)
        state = practice.state()
        self.assertTrue(state["distance_seen"])
        self.assertNotIn("distance", state["problems"])

    def test_problems_is_guarded_by_lock_without_holding_it_during_hardware_calls(self):
        rover = Rover(drive=simulator.Drive())

        # state() must read _problems under _lock, not before acquiring it.
        got = []
        with rover._lock:
            reader = threading.Thread(target=lambda: got.append(rover.state()["problems"]))
            reader.start()
            time.sleep(0.05)
            rover._problems["drive"] = "loose cable"
        reader.join(2)
        self.assertEqual(got, [{"drive": "loose cable"}])

        # _step() must not hold _lock during action(), but must wait for _lock to update _problems.
        ran = threading.Event()

        def failing_action():
            ran.set()
            raise OSError("bump")

        with self.assertLogs("rover", "ERROR"):
            with rover._lock:
                worker = threading.Thread(target=rover._step, args=("map", failing_action))
                worker.start()
                self.assertTrue(ran.wait(1), "_lock was held during action()")
                time.sleep(0.05)
                self.assertNotIn("map", rover._problems)
            worker.join(2)
        self.assertEqual(rover._problems["map"], "bump")

    def test_line_settings_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "guide.json"
            rover = Rover(guide_file=file)
            self.assertEqual(rover._guide, GUIDE)
            rover.set_guide(height=0.15, tilt=-99, width=0.3)
            self.assertEqual(Rover(guide_file=file)._guide, {"height": 0.15, "tilt": -30, "width": 0.3})
            file.write_text("oops")
            with self.assertLogs("rover", "WARNING"):
                self.assertEqual(Rover(guide_file=file)._guide, GUIDE)


class FakeImage:
    def convert(self, mode):
        return self

    def save(self, buffer, format, quality):
        buffer.write(b"picture")


class CameraFeedTest(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.store = None

    def open(self, store):
        self.log.append("on")
        self.store = store
        store(FakeImage())
        return lambda: self.log.append("off")

    def test_only_on_while_wanted(self):
        feed = CameraFeed(self.open, idle=0.4)
        self.addCleanup(feed.rest)
        time.sleep(0.2)
        self.assertEqual(self.log, [])  # Off until someone looks.
        self.assertFalse(feed.waking)
        for _ in range(6):  # Looking keeps it on for longer than idle.
            self.assertEqual(feed.frame(0), (1, b"picture"))
            time.sleep(0.1)
        self.assertEqual(self.log, ["on"])
        time.sleep(0.7)
        self.assertEqual(self.log, ["on", "off"])
        self.assertIsNone(feed.problem)
        self.assertIsNone(feed._image)  # The old picture is not shown as live.
        self.assertEqual(feed.frame(1), (2, b"picture"))
        self.assertEqual(self.log, ["on", "off", "on"])

    def test_numbers(self):
        feed = CameraFeed(self.open)
        self.addCleanup(feed.rest)
        self.assertEqual(feed.frame(0), (1, b"picture"))
        self.assertIsNone(feed.frame(1, timeout=0.01))
        self.assertEqual(feed.frame(900), (1, b"picture"))  # Server restarted.

    def test_faces_can_wake_it(self):
        feed = CameraFeed(self.open)
        self.addCleanup(feed.rest)
        self.assertIsInstance(feed.latest(), FakeImage)

    def test_missing_camera_is_tried_again(self):
        def broken(store):
            if not self.log:
                self.log.append("failed")
                raise OSError("no camera")
            return self.open(store)

        with mock.patch("rover.robot.CAMERA_RETRY", 0.2), self.assertLogs("rover", "ERROR"):
            feed = CameraFeed(broken)
            self.addCleanup(feed.rest)
            self.assertIsNone(feed.latest())
            self.assertEqual(feed.problem, "no camera")
            self.assertFalse(feed.waking)
            self.assertEqual(feed.frame(0), (1, b"picture"))
        self.assertIsNone(feed.problem)

    def test_stuck_camera_is_opened_again(self):
        with mock.patch("rover.robot.CAMERA_STALE_AFTER", 0.2), self.assertLogs("rover", "ERROR"):
            feed = CameraFeed(self.open)
            self.addCleanup(feed.rest)
            self.assertEqual(feed.frame(0), (1, b"picture"))
            self.assertEqual(feed.frame(1), (2, b"picture"))
        self.assertEqual(self.log[:3], ["on", "off", "on"])


class FaceTest(unittest.TestCase):
    def wait_for(self, check):
        end = time.monotonic() + 5
        while not check() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(check())

    def test_program_runs_only_while_wanted(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            copy = "import sys; f = open(sys.argv[1], 'a')\nfor line in sys.stdin: f.write(line); f.flush()\nf.write('end')"
            wanted = None
            face = Face(lambda: wanted, (sys.executable, "-c", copy, str(out)))
            time.sleep(0.3)
            self.assertFalse(out.exists())
            wanted = {"mood": "happy"}
            self.wait_for(lambda: out.exists() and out.read_text() == '{"mood": "happy"}\n')
            wanted = {"mood": "normal"}
            self.wait_for(lambda: out.read_text().endswith('{"mood": "normal"}\n'))
            wanted = None
            self.wait_for(lambda: out.read_text().endswith("end"))
            self.assertIsNone(face.problem)

    def test_screen_is_given_the_pin_then_left_to_the_menu(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch("rover.robot.PIN_SHOWN", 0.6):
            out = Path(folder) / "out"
            copy = "import sys; f = open(sys.argv[1], 'a')\nfor line in sys.stdin: f.write(line); f.flush()\nf.write('end')"
            rover, watching = Rover(), [True]
            Face(lambda: rover.expression() if watching else None, (sys.executable, "-c", copy, str(out)))
            rover.show_pin("90817263")
            self.wait_for(lambda: out.exists() and out.read_text().endswith("end"))
            watching.clear()  # Another test's pretend clock must not set it off again.
            sent, end = out.read_text().split("\n")
            self.assertEqual((json.loads(sent)["text"], end), ("PIN: 90817263", "end"))

    def test_the_screen_has_the_pin_for_a_minute_and_no_longer(self):
        now = [1000.0]
        clock = types.SimpleNamespace(monotonic=lambda: now[0], time=time.time, sleep=time.sleep)
        with mock.patch("rover.robot.time", clock):
            rover = Rover()
            rover.used()
            eyes = rover.expression()
            rover.show_pin("90817263")
            rover.say("Beep")  # Typed words and greetings wait their turn.
            for seconds in (0, 30, 59.9):
                now[0] = 1000 + seconds
                self.assertEqual(rover.expression()["text"], "PIN: 90817263", seconds)
            now[0] = 1060
            self.assertIsNone(rover.expression())  # No page is open, so pi-top's menu comes back,
            rover.used()
            self.assertEqual(rover.expression(), eyes)  # and with one open, the eyes.
            rover.show_pin("90817263")  # Asking again starts a new minute.
            now[0] = 1119.9
            self.assertEqual(rover.expression()["text"], "PIN: 90817263")
            rover._closing = True
            self.assertIsNone(rover.expression())

    def test_broken_screen_is_reported_and_tried_again(self):
        with mock.patch("rover.face.RETRY", 0.1), mock.patch("rover.face.STARTED", 0.2), \
                self.assertLogs("face", "ERROR"):
            wanted = {}
            face = Face(lambda: wanted, (sys.executable, "-c", "raise SystemExit(1)"))
            self.wait_for(lambda: face.problem)
            face._command = (sys.executable, "-c", "import sys; sys.stdin.read()")
            self.wait_for(lambda: face.problem is None)
            wanted = None
            self.wait_for(lambda: face._child is None)

    def test_expressions(self):
        rover = Rover()
        self.assertIsNone(rover.expression())  # Nobody is using it.
        rover.used()
        self.assertEqual(rover.expression(), {"mood": "normal", "text": None, "gaze": [0, 0]})
        rover.look(PAN_LIMIT, 0)
        self.assertEqual(rover.expression()["gaze"], [-1, 0])
        rover._blocked = True
        self.assertEqual(rover.expression()["mood"], "surprised")
        rover.greet("Hi Ada")
        self.assertEqual((rover.expression()["mood"], rover.expression()["text"]), ("happy", None))
        rover.say("Beep")
        self.assertEqual(rover.expression()["text"], "Beep")
        with mock.patch("rover.robot.READ_TIME", 0):
            self.assertIsNone(rover.expression()["text"])
        with mock.patch("rover.robot.CAMERA_IDLE", 0):
            self.assertIsNone(rover.expression())

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
    def test_drawing(self):
        pictures = [draw(), draw("happy"), draw("surprised"), draw(lid=0.1), draw(gaze=(1, 1)), draw(gaze=(-1, -1))]
        self.assertEqual(len({picture.tobytes() for picture in pictures}), len(pictures))
        for picture in pictures:
            self.assertEqual((picture.size, picture.mode), ((128, 64), "1"))
            box = picture.getbbox()
            self.assertTrue(box[0] > 0 and box[1] > 0 and box[2] < 128 and box[3] < 64, box)


class PowerOffTest(unittest.TestCase):
    def test_no_motors(self):
        rover = Rover()
        rover.power_off = mock.Mock()
        rover.turn_off()
        rover.power_off.assert_called_once()

    def test_asks_whether_it_is_allowed_first(self):
        for code in (0, 1):
            with mock.patch("rover.robot.subprocess.run") as run, mock.patch("rover.robot.threading.Timer") as timer:
                run.return_value.returncode = code
                if code:
                    self.assertRaises(BusyError, power_off)
                else:
                    power_off()
                self.assertEqual(run.call_args[0][0], ["sudo", "-n", "-l", "systemctl", "poweroff"])
                self.assertEqual(timer.called, not code)


class WebTest(unittest.TestCase):
    def setUp(self):
        self.rover = simulator.connect()
        self.rover.start()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pin = Pin(Path(folder.name) / "pin.json")
        self.cookie = "other=1; rover=" + self.pin.cookie
        self.server = make_server(self.rover, self.pin, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.rover.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.connection = http.client.HTTPConnection(*self.server.server_address)
        self.addCleanup(self.connection.close)

    def call(self, method, path, body=None, headers=None):
        self.connection.request(method, path, body, dict({"Cookie": self.cookie}, **headers or {}))
        reply = self.connection.getresponse()
        return reply.status, reply.read()

    def drive(self, headers=None, **changes):
        data = dict({"x": 0, "y": 1, "speed": 0.2, "client": "t", "seq": 1, "press": 1}, **changes)
        return self.call("POST", "/drive", json.dumps(data), headers)[0]

    def test_pages(self):
        self.assertIn(b"Robot remote", self.call("GET", "/")[1])
        self.assertTrue(json.loads(self.call("GET", "/state")[1])["simulated"])
        self.assertEqual(json.loads(self.call("GET", "/state")[1])["battery"]["percent"], 76)
        self.assertIn(b"<svg", self.call("GET", "/frame?after=0")[1])
        self.assertEqual(self.call("GET", "/../server.py")[0], 404)

    def test_page_icons(self):
        class HeadLinks(HTMLParser):
            def __init__(self):
                super().__init__()
                self.links = []
                self.metas = []

            def handle_starttag(self, tag, attrs):
                items = dict(attrs)
                if tag == "link":
                    self.links.append(items)
                elif tag == "meta":
                    self.metas.append(items)

        def decode_png(data):
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            pos, ihdr, idat = 8, None, bytearray()
            while pos < len(data):
                length = struct.unpack(">I", data[pos:pos + 4])[0]
                kind = data[pos + 4:pos + 8]
                chunk = data[pos + 8:pos + 8 + length]
                crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
                self.assertEqual(crc, zlib.crc32(kind + chunk) & 0xffffffff)
                pos += 12 + length
                if kind == b"IHDR":
                    ihdr = struct.unpack(">IIBBBBB", chunk)
                elif kind == b"IDAT":
                    idat.extend(chunk)
            self.assertIsNotNone(ihdr)
            raw = zlib.decompress(bytes(idat))
            self.assertGreater(len(raw), 0)
            return ihdr

        page = self.call("GET", "/")[1].decode("utf-8")
        self.assertIn("<title>Robot remote</title>", page)
        parser = HeadLinks()
        parser.feed(page)
        self.assertIn({"name": "apple-mobile-web-app-title", "content": "Robot"}, parser.metas)

        svg_links = [l for l in parser.links if l.get("rel") == "icon" and l.get("type") == "image/svg+xml"]
        self.assertEqual(len(svg_links), 1)
        svg_href = svg_links[0].get("href", "")
        self.assertTrue(svg_href.startswith("data:image/svg+xml,"))
        svg_root = ET.fromstring(unquote(svg_href.split(",", 1)[1]))
        self.assertTrue(svg_root.tag.endswith("svg"))
        self.assertGreater(len(list(svg_root)), 0)

        png_links = [l for l in parser.links if l.get("rel") == "icon" and l.get("type") == "image/png"]
        self.assertEqual(len(png_links), 1)
        png_href = png_links[0].get("href", "")
        self.assertTrue(png_href.startswith("data:image/png;base64,"))
        small_png = base64.b64decode(png_href.split(",", 1)[1], validate=True)
        w, h, *_ = decode_png(small_png)
        self.assertEqual((w, h), (32, 32))

        touch_links = [l for l in parser.links if l.get("rel") == "apple-touch-icon"]
        self.assertEqual(len(touch_links), 1)
        self.assertEqual(touch_links[0].get("href"), "/apple-touch-icon.png")
        self.assertEqual(touch_links[0].get("sizes"), "180x180")

        self.connection.request("GET", "/apple-touch-icon.png", None, {"Cookie": self.cookie})
        reply = self.connection.getresponse()
        touch_png = reply.read()
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.getheader("Content-Type"), "image/png")
        w, h, bit_depth, color_type, *_ = decode_png(touch_png)
        self.assertEqual((w, h), (180, 180))
        self.assertEqual((bit_depth, color_type), (8, 2))  # Opaque RGB: solid background to the edges.

        self.assertEqual(self.call("GET", "/icon.svg")[0], 404)
        self.assertEqual(self.call("POST", "/apple-touch-icon.png", "{}")[0], 404)
        self.assertEqual(self.call("GET", "/apple-touch-icon.png",
                                   headers={"Origin": "http://evil.example"})[0], 403)
        source_svg = ET.fromstring((Path(__file__).resolve().parent.parent / "rover" / "web" / "icon.svg").read_text())
        self.assertTrue(source_svg.tag.endswith("svg"))
        self.assertEqual(source_svg.attrib.get("viewBox"), "0 0 180 180")

    def test_nothing_private_without_the_pin(self):
        for cookie in ("", "rover=", "rover=wrong", "rover=\xe9", "rover=" + self.pin.pin):
            self.cookie = cookie
            for path in ("/state", "/frame?after=0", "/faces", "/faces/photo?id=x", "/apple-touch-icon.png", "/nothing"):
                self.assertEqual(self.call("GET", path)[0], 401, path)
            for path in ("/drive", "/look", "/say", "/guide", "/auto-stop", "/reset-map", "/turn-off", "/sleep", "/wake",
                         "/faces", "/faces/remove", "/faces/test", "/faces/watch", "/faces/follow", "/pin/"):
                self.assertEqual(self.call("POST", path, "{}")[0], 401, path)
            self.assertEqual(self.call("GET", "/")[0], 200)  # The page itself, to type the PIN on.
        self.assertEqual(self.rover._wanted_drive, STOPPED)

    def test_typing_the_pin(self):
        self.cookie = ""
        self.connection.request("POST", "/pin", json.dumps({"pin": self.pin.pin}))
        reply = self.connection.getresponse()
        reply.read()
        self.assertEqual(reply.status, 200)
        cookie = reply.getheader("Set-Cookie")
        self.assertIn("HttpOnly; SameSite=Strict", cookie)
        self.cookie = cookie.split(";")[0]
        self.assertEqual(self.call("GET", "/state")[0], 200)

    def test_guessing_the_pin(self):
        known, self.cookie = self.cookie, ""
        for _ in range(WRONG_TRIES):
            self.assertEqual(self.call("POST", "/pin", '{"pin": "x"}')[0], 403)
        right = json.dumps({"pin": self.pin.pin})
        self.assertEqual(self.call("POST", "/pin", right)[0], 429)  # Even the right one waits,
        self.cookie = known
        self.assertEqual(self.call("GET", "/state")[0], 200)  # but known devices carry on.
        self.pin._wrong = [when - 61 for when in self.pin._wrong]
        self.assertEqual(self.call("POST", "/pin", right)[0], 200)

    def show(self, show=True, headers=None):
        """Press "Show it on the robot" on a device that hasn't typed the PIN."""
        self.connection.request("POST", "/pin", json.dumps({"show": show}), headers or {})
        reply = self.connection.getresponse()
        self.assertIsNone(reply.getheader("Set-Cookie"))  # It never lets the device in.
        body = reply.read()
        self.assertNotIn(self.pin.pin.encode(), body)
        return reply.status, json.loads(body)

    def on_screen(self):
        return (self.rover.expression() or {}).get("text")

    def use_made_up_pin(self):
        """One long enough that it can't turn up in an answer or the log by chance."""
        self.pin.pin = "908172635445"
        self.rover.screen = types.SimpleNamespace(problem=None)

    def test_show_the_pin_on_the_robot(self):
        self.use_made_up_pin()
        with mock.patch.object(self.rover.voice, "put") as spoken, self.assertLogs(level="DEBUG") as logged:
            self.assertEqual(self.show(), (200, {"ok": True}))
            self.assertEqual(self.on_screen(), "PIN: " + self.pin.pin)
            state = self.call("GET", "/state")[1]
        self.assertNotIn(self.pin.pin.encode(), state)
        self.assertNotIn(self.pin.pin, "\n".join(logged.output))
        spoken.assert_not_called()

    def test_asking_after_the_screen_shows_nothing(self):
        self.use_made_up_pin()
        self.assertEqual(self.show(False), (200, {"ok": True}))
        self.assertIsNone(self.on_screen())
        for wrong in (1, "yes", None):
            self.assertEqual(self.show(wrong)[0], 400, wrong)
        self.assertIsNone(self.on_screen())

    def test_says_so_if_the_screen_is_not_working(self):
        self.use_made_up_pin()
        for screen in (None, types.SimpleNamespace(problem="The program that draws the eyes stopped")):
            self.rover.screen = screen
            for show in (True, False):
                status, answer = self.show(show)
                self.assertEqual(status, 503)
                self.assertIn("screen isn't working", answer["error"])
                self.assertIn("python3 -m rover.pin", answer["error"])
        # The eyes are tried again every few seconds, so it still shows if the screen comes back.
        self.assertEqual(self.on_screen(), "PIN: " + self.pin.pin)

    def test_showing_the_pin_keeps_the_limit_on_wrong_ones(self):
        self.use_made_up_pin()
        known, self.cookie = self.cookie, ""
        for _ in range(WRONG_TRIES - 1):
            self.assertEqual(self.call("POST", "/pin", '{"pin": "x"}')[0], 403)
        for _ in range(WRONG_TRIES):  # Showing it isn't a wrong try,
            self.assertEqual(self.show()[0], 200)
        self.assertEqual(self.call("POST", "/pin", '{"pin": "x"}')[0], 403)
        self.assertEqual(self.show()[0], 200)  # and doesn't start the count again.
        self.assertEqual(self.call("POST", "/pin", json.dumps({"pin": self.pin.pin}))[0], 429)

    def test_a_website_cannot_show_the_pin(self):
        self.use_made_up_pin()
        for headers in ({"Host": "evil.example:8080"}, {"Origin": "http://evil.example"}):
            self.assertEqual(self.show(headers=headers)[0], 403)
        self.assertIsNone(self.on_screen())

    def test_refuses_a_website_pointing_its_name_at_the_robot(self):
        fake = {"Host": "evil.example:8080", "Origin": "http://evil.example:8080"}
        self.assertEqual(self.drive(fake), 403)
        self.assertEqual(self.call("POST", "/pin", "{}", fake)[0], 403)
        for path in ("/", "/state", "/faces", "/apple-touch-icon.png"):
            self.assertEqual(self.call("GET", path, headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.rover._wanted_drive, STOPPED)
        for host in ("192.168.1.20:8080", "[fe80::1]:8080", "localhost", "pi-top", "pi-top.local:8080", "PI-TOP.LAN."):
            self.assertTrue(is_home_address(host), host)
        for host in ("", ":8080", "evil.example", "pi-top.local.evil.example", "192.168.1.20.evil.example", "[", "evillocal.com"):
            self.assertFalse(is_home_address(host), host)

    def test_second_copy_never_touches_the_robot(self):
        port = str(self.server.server_address[1])
        with mock.patch("sys.argv", ["rover", "--dry-run", "--host", "127.0.0.1", "--port", port]), \
                mock.patch("rover.server.Pin", return_value=self.pin), \
                mock.patch("rover.server.signal.signal"), \
                mock.patch("rover.simulator.connect") as connect, self.assertRaises(SystemExit):
            main()
        connect.assert_not_called()

    def test_drive(self):
        self.assertEqual(self.drive(), 200)
        self.assertNotEqual(self.rover._wanted_drive, STOPPED)

    def test_page_is_told_when_a_press_has_timed_out(self):
        def answer(**changes):
            data = dict({"x": 0, "y": 1, "speed": 0.2, "client": "t"}, **changes)
            return json.loads(self.call("POST", "/drive", json.dumps(data))[1])

        self.assertEqual(answer(seq=1, press=1), {"ok": True, "timed_out": False})
        time.sleep(DRIVE_TIMEOUT + 0.2)
        self.assertEqual(answer(seq=2, press=1), {"ok": True, "timed_out": True})
        self.assertEqual(self.rover._wanted_drive, STOPPED)
        self.assertEqual(answer(seq=3, press=2), {"ok": True, "timed_out": False})
        self.assertNotEqual(self.rover._wanted_drive, STOPPED)

    def test_distance_and_lines(self):
        time.sleep(0.2)
        state = json.loads(self.call("GET", "/state")[1])
        self.assertAlmostEqual(state["distance"], 1.95)
        self.assertTrue(state["distance_seen"])
        self.rover._pose = (1.5, 0.0, 0.0)
        time.sleep(0.2)
        self.assertAlmostEqual(json.loads(self.call("GET", "/state")[1])["distance"], 0.45)
        settings = {"height": 0.2, "tilt": 3, "width": 0.25}
        self.assertEqual(self.call("POST", "/guide", json.dumps(settings))[0], 200)
        guide = json.loads(self.call("GET", "/state")[1])["guide"]
        self.assertEqual({key: guide[key] for key in settings}, settings)
        self.assertEqual(self.call("POST", "/guide", '{"height": 1}')[0], 400)

    def test_failed_guide_save_keeps_old_file_and_tells_page(self):
        path = self.rover._guide_file
        old = path.read_bytes()

        def broken_write(write, contents):
            write(contents[:5])
            raise OSError("disk full")

        with during_write(broken_write), self.assertLogs("rover", "ERROR"):
            status, body = self.call("POST", "/guide", json.dumps(dict(GUIDE, tilt=10)))
        self.assertGreaterEqual(status, 400)
        self.assertIn("save", json.loads(body)["error"])
        self.assertEqual(path.read_bytes(), old)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_damaged_people_notice_on_page(self):
        folder = Path(self.rover.practice_folder.name)
        (folder / "people.json").write_text("{")
        with self.assertLogs("faces", "WARNING"):
            self.rover.greeter = Greeter(lambda: None, self.rover.greet, folder=folder)
        answer = json.loads(self.call("GET", "/faces")[1])
        self.assertEqual(answer["people"], [])
        self.assertIn("damaged", answer["warning"])
        self.assertNotIn("camera", answer["warning"])
        self.assertEqual(json.loads(self.call("GET", "/state")[1])["face_warning"], answer["warning"])

    def test_auto_stop_switch(self):
        for on in (False, True):
            self.assertEqual(self.call("POST", "/auto-stop", json.dumps({"on": on}))[0], 200)
            self.assertIs(json.loads(self.call("GET", "/state")[1])["auto_stop"], on)
        self.assertEqual(self.call("POST", "/auto-stop", '{"on": "no"}')[0], 400)
        self.assertTrue(self.rover.auto_stop)

    def test_turning_off(self):
        calls = []
        self.rover.power_off = lambda: calls.append(self.rover._wanted_drive)
        self.assertEqual(self.drive(), 200)
        self.assertEqual(self.call("GET", "/turn-off")[0], 404)  # A link can't do it.
        self.assertEqual(self.call("POST", "/turn-off", "{}", {"Origin": "http://elsewhere.example"})[0], 403)
        self.assertEqual(calls, [])
        self.assertEqual(self.call("POST", "/turn-off", "{}")[0], 200)
        self.assertEqual(calls, [STOPPED])  # The wheels stop first.
        self.rover.power_off = None
        self.assertEqual(self.call("POST", "/turn-off", "{}")[0], 503)

    def test_turning_off_waits_for_the_wheels_and_ignores_driving(self):
        motors = self.rover._drive
        self.assertEqual(self.drive(), 200)
        time.sleep(0.2)
        self.assertGreater(motors.left_motor._speed, 0)
        calls = []
        self.rover.power_off = lambda: calls.append((motors.left_motor._speed, motors.right_motor._speed))
        self.assertEqual(self.call("POST", "/turn-off", "{}")[0], 200)
        self.assertEqual(calls, [STOPPED])
        self.drive(seq=2)
        self.drive(client="phone")
        time.sleep(0.2)
        self.assertEqual((motors.left_motor._speed, motors.right_motor._speed), STOPPED)
        self.assertEqual(self.rover._wanted_drive, STOPPED)

    def test_driving_after_turn_off_is_refused(self):
        self.rover.power_off = mock.Mock(side_effect=BusyError("Use the menu"))
        self.drive()
        self.assertEqual(self.call("POST", "/turn-off", "{}")[0], 503)
        self.drive(seq=2)
        self.assertEqual(self.rover._wanted_drive, STOPPED)
        self.drive(seq=3, press=2)
        self.assertNotEqual(self.rover._wanted_drive, STOPPED)

    def test_refuses_bad_requests(self):
        for bad in ({"x": float("nan")}, {"y": "fast"}, {"speed": None}, {"seq": True},
                    {"press": True}, {"press": "1"}, {"press": None}, {"press": float("inf")}):
            self.assertEqual(self.drive(**bad), 400, bad)
        self.assertEqual(self.call("POST", "/drive", "not json")[0], 400)
        self.assertEqual(self.call("POST", "/say", '{"text": "  "}')[0], 400)
        self.assertEqual(self.drive({"Origin": "http://elsewhere.example"}), 403)
        self.assertEqual(self.rover._wanted_drive, STOPPED)
        self.assertEqual(self.call("POST", "/say", "x" * 5000)[0], 413)

    def test_faces(self):
        def post(path, **data):
            status, body = self.call("POST", path, json.dumps(data))
            return status, json.loads(body)

        self.assertEqual(post("/faces/test")[0], 400)  # Nobody added yet.
        photo = base64.b64encode(b"p" * 9000).decode()
        status, answer = post("/faces", name="Ada", greeting="Hi Ada", photo=photo)
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", "/faces/photo?id=" + answer["id"]), (200, b"p" * 9000))
        self.assertEqual(self.call("GET", "/faces/photo?id=../people")[0], 404)
        self.assertEqual(post("/faces/test")[1]["seen"], [{"name": "Ada", "likeness": 1.0}])
        self.assertEqual(post("/faces", name="Bo", photo="!!")[0], 400)
        self.assertEqual(post("/faces", name="Bo")[0], 400)
        post("/faces/watch", on=True)
        self.assertTrue(json.loads(self.call("GET", "/state")[1])["greeting"])
        self.assertFalse(json.loads(self.call("GET", "/state")[1])["following"])
        self.assertEqual(post("/faces/follow", on=True)[0], 200)
        state = json.loads(self.call("GET", "/state")[1])
        self.assertTrue(state["following"] and state["greeting"])
        post("/faces/watch", on=False)
        state = json.loads(self.call("GET", "/state")[1])
        self.assertTrue(state["following"] and not state["greeting"])
        post("/faces/follow", on=False)
        self.assertFalse(json.loads(self.call("GET", "/state")[1])["following"])
        post("/faces/remove", id=answer["id"])
        self.assertEqual(json.loads(self.call("GET", "/faces")[1]), {"people": []})
        self.assertEqual(self.call("GET", "/faces/photo?id=" + answer["id"])[0], 404)


class PinTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "data" / "pin.json"

    def test_kept_private_and_after_a_restart(self):
        pin = Pin(self.file)
        self.assertRegex(pin.pin, "^[0-9]{6}$")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual((Pin(self.file).pin, Pin(self.file).cookie), (pin.pin, pin.cookie))

    def test_new_pin_forgets_old_devices(self):
        old = Pin(self.file)
        self.file.write_text(json.dumps(dict(json.loads(self.file.read_text()), pin="2468")))
        new = Pin(self.file)
        self.assertTrue(new.check("2468"))
        self.assertFalse(new.knows(old.cookie))

    def test_damaged_file_never_means_no_pin(self):
        Pin(self.file)
        key = "ab" * 32
        for bad in ("", "{}", "[]", '{"pin": "", "key": "%s"}' % key, '{"pin": "12", "key": "%s"}' % key,
                    '{"pin": "123456", "key": ""}', '{"pin": 0123, "key": "%s"}' % key):
            self.file.write_text(bad)
            with self.assertRaises(SystemExit, msg=bad):
                Pin(self.file)


class PinPrivacyTest(unittest.TestCase):
    """Runs a copy of the program in a temporary folder, so it never sees a real PIN."""

    PIN, KEY = "90817263", "5ec2e7" * 8

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        shutil.copytree(Path(__file__).resolve().parent.parent / "rover", self.folder / "rover",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.data = self.folder / "data"
        self.file = self.data / "pin.json"
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

    def save(self, text=None):
        self.data.mkdir()
        self.file.write_text(text or json.dumps({"pin": self.PIN, "key": self.KEY}))

    def show_pin(self):
        done = subprocess.run([sys.executable, "-m", "rover.pin"], cwd=self.folder, env=self.env, timeout=20,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertNotIn(self.KEY, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done

    def start(self, out):
        """Start the practice robot, and wait until its page answers."""
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        program = subprocess.Popen(
            [sys.executable, "-m", "rover", "--dry-run", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=self.folder, env=self.env, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        self.addCleanup(program.wait, 10)
        self.addCleanup(program.kill)
        for _ in range(200):
            try:
                self.assertEqual(self.ask("GET", "/")[0], 200)
                return program
            except ConnectionRefusedError:
                self.assertIsNone(program.poll(), "the program ended early")
                time.sleep(0.05)
        self.fail("the program didn't start")

    def ask(self, method, path, body=None, cookie=""):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body, {"Cookie": cookie})
            reply = connection.getresponse()
            reply.read()
            return reply.status, reply.getheader("Set-Cookie")
        finally:
            connection.close()

    def finish(self, program):
        program.send_signal(signal.SIGINT)
        self.assertEqual(program.wait(10), 0)

    def test_log_never_shows_the_pin(self):
        self.save()
        log = self.folder / "log"
        with log.open("wb") as out:
            program = self.start(out)
            self.assertEqual(self.ask("POST", "/pin", '{"pin": "1234"}')[0], 403)
            status, cookie = self.ask("POST", "/pin", json.dumps({"pin": self.PIN}))
            self.assertEqual(status, 200)
            cookie = cookie.split(";")[0]
            self.assertEqual(self.ask("GET", "/state", cookie=cookie)[0], 200)
            self.assertEqual(self.ask("POST", "/say", "not json", cookie)[0], 400)
            self.finish(program)
        text = log.read_text()
        self.assertIn("http://127.0.0.1:{}".format(self.port), text)
        self.assertIn("python3 -m rover.pin", text)
        for secret in (self.PIN, self.KEY, cookie.partition("=")[2]):
            self.assertNotIn(secret, text)

    def test_terminal_shows_the_pin_but_not_the_key(self):
        import pty  # Not on Windows.
        self.save()
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        try:
            program = self.start(theirs)
            self.finish(program)
            text = os.read(ours, 65536).decode()
        finally:
            os.close(theirs)
        self.assertIn("The PIN is:  " + self.PIN, text)
        self.assertNotIn(self.KEY, text)

    def test_command_prints_only_the_pin(self):
        self.save()
        done = self.show_pin()
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, self.PIN + "\n", ""))

    def test_command_never_makes_a_pin(self):
        for folder_exists in (False, True):
            if folder_exists:
                self.data.mkdir()
            done = self.show_pin()
            self.assertNotEqual(done.returncode, 0)
            self.assertEqual(done.stdout, "")
            self.assertIn("Start the robot's program first", done.stderr)
            self.assertEqual(self.data.exists(), folder_exists)
            self.assertFalse(self.file.exists())

    def test_command_explains_a_damaged_file(self):
        self.save("x")
        for bad in ('{"pin": "%s", "key": "%s"' % (self.PIN, self.KEY),
                    '{"pin": "%s", "key": "%sz"}' % (self.PIN, self.KEY),
                    '{"pin": "%sx", "key": "%s"}' % (self.PIN, self.KEY)):
            self.file.write_text(bad)
            done = self.show_pin()
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("is damaged", done.stderr)
            self.assertNotIn(self.PIN, done.stdout + done.stderr)
            self.assertEqual(self.file.read_text(), bad)

    @unittest.skipIf(getattr(os, "geteuid", int)() == 0, "root can read every file")
    def test_command_explains_a_file_it_may_not_read(self):
        self.save()
        self.file.chmod(0)
        done = self.show_pin()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("same user", done.stderr)
        self.assertEqual(done.stdout, "")


class PretendEngine:
    """Photos b"a" and b"b" are different people; view is who the camera sees."""

    prints = {b"a": [1.0, 0.0], b"b": [0.0, 1.0]}
    view = []

    def learn(self, photo):
        if photo not in self.prints:
            raise FaceError("no face")
        return self.prints[photo], photo

    def look_where(self, picture):
        return [(face, (0.4, 0.4, 0.2, 0.2)) for face in self.view]


class GreeterTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.said = []
        self.engine = PretendEngine()
        self.greeter = self.make()

    def make(self):
        greeter = Greeter(lambda: "picture", self.said.append, lambda: self.engine,
                          self.folder.name, every=0.05, again_after=0.6)
        self.addCleanup(greeter.watch, False)
        return greeter

    def test_knows_people_and_strangers(self):
        self.greeter.save("", "Ada", "", b"a")
        self.greeter.save("", "Bo", "Yo Bo", b"b")
        self.engine.view = [[0.9, 0.436], [-1.0, 0.0]]
        self.assertEqual([face["name"] for face in self.greeter.test()["seen"]], ["Ada", None])
        self.assertEqual(self.said, ["Hello, Ada!"])

    def test_people_are_remembered_after_a_restart(self):
        key = self.greeter.save("", "Ada", "", b"a")
        self.greeter.save(key, "Ada", "Welcome back", b"b")
        self.assertEqual(self.make().people(),
                         [{"id": key, "name": "Ada", "greeting": "Welcome back", "photos": 2}])

    def test_damaged_people_are_kept_and_new_people_can_be_saved(self):
        folder = Path(self.folder.name)
        path = folder / "people.json"
        backups = {}
        for contents in (b'{"private":', b"[]", b'{"private": {}}',
                         b'{"private": {"name":"A","greeting":"Hi","prints":[["bad"]]}}'):
            with self.subTest(contents=contents):
                path.write_bytes(contents)
                path.chmod(0o644)
                with self.assertLogs("faces", "WARNING") as logs:
                    greeter = self.make()
                self.assertNotIn("private", str(logs.output))
                self.assertEqual(greeter.people(), [])
                self.assertFalse(path.exists())
                backup, = set(folder.glob("people-*.json")) - backups.keys()
                self.assertIn(backup.name, str(logs.output))
                backups[backup] = contents
                key = greeter.save("", "Ada", "", b"a")
                self.assertEqual(self.make().people(), greeter.people())
                for file in (path, folder / (key + ".jpg"), *backups):
                    self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
                for file, original in backups.items():
                    self.assertEqual(file.read_bytes(), original)

    def test_bad_photo_adds_nobody(self):
        with self.assertRaises(FaceError):
            self.greeter.save("", "Ada", "", b"a wall")
        self.assertEqual(self.greeter.people(), [])

    def test_greets_once_until_they_leave_and_return(self):
        self.greeter.save("", "Ada", "Hi", b"a")
        self.engine.view = [[1.0, 0.0]]
        time.sleep(0.3)
        self.assertEqual(self.said, [])  # Off until switched on.
        self.greeter.watch(True)
        time.sleep(1.0)
        self.assertEqual(self.said, ["Hi"])  # Still there: not greeted again.
        self.engine.view = []
        time.sleep(1.0)
        self.engine.view = [[1.0, 0.0]]
        time.sleep(0.4)
        self.assertEqual(self.said, ["Hi", "Hi"])
        self.greeter.watch(False)

    def test_watching_survives_a_fault(self):
        self.greeter.save("", "Ada", "Hi", b"a")
        good, self.engine.look_where = self.engine.look_where, None
        with self.assertLogs("faces", "ERROR"):
            self.greeter.watch(True)
            time.sleep(0.4)
        self.assertIsNotNone(self.greeter.problem)
        self.engine.view, self.engine.look_where = [[1.0, 0.0]], good
        time.sleep(0.5)
        self.assertIsNone(self.greeter.problem)
        self.assertEqual(self.said, ["Hi"])


if __name__ == "__main__":
    unittest.main()
