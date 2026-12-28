"""Does the robot notice a wheel that isn't keeping up? No robot is needed."""

import json
import math
import random
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from rover import simulator
from rover.robot import Rover
from rover.wheels import STRIKES, Strikes


class StrikesTest(unittest.TestCase):
    def test_one_bump_is_not_enough(self):
        strikes = Strikes()
        for wheel in ("left", None, "left", None, "right", "left", "right"):
            strikes.add(wheel)
            self.assertIsNone(strikes.fault)

    def test_goes_away_after_driving_well(self):
        strikes = Strikes()
        for _ in range(STRIKES + 5):
            strikes.add("left")
        for _ in range(STRIKES):
            self.assertEqual(strikes.fault, "left")
            strikes.add(None)
        self.assertIsNone(strikes.fault)


class WheelTest(unittest.TestCase):
    """Drives the practice robot by a pretend clock, so that this takes no time."""

    def setUp(self):
        self.now = 100.0
        for name, fake in (("monotonic", lambda: self.now), ("sleep", lambda seconds: None)):
            patch = mock.patch("time." + name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(self.finish_saving)
        self.file = Path(folder.name) / "gyro.json"
        self.random = random.Random(1)
        self.motors = simulator.Drive()
        self.make(self.gyroscope)

    def make(self, gyro, remember=False):
        self.finish_saving()
        if not remember:
            self.file.unlink(missing_ok=True)
        self.rover = Rover(drive=self.motors, gyro=gyro, gyro_file=self.file)
        self.go(0, 0, 4)

    def finish_saving(self):
        for thread in threading.enumerate():
            if thread.name == "save gyroscope":
                thread.join(10)

    def saved(self):
        """Which way is up, going by the file."""
        self.finish_saving()
        return json.loads(self.file.read_text())["up"] if self.file.exists() else None

    def gyroscope(self):
        """Fixed on at an angle and upside down, and never quite 0, like a real one."""
        spin = self.motors.gyroscope()[2]
        return [part * spin + offset + self.random.gauss(0, 0.3)
                for part, offset in ((0.6, 6.0), (0.0, -1.5), (-0.8, -9.0))]

    def turned_round(self):
        """The same, once the pi-top has been fixed on the other way up."""
        return [-part for part in self.gyroscope()]

    def check(self):
        return self.rover.state()["slip_check"]

    def assert_up(self, up, wanted):
        self.assertGreater(sum(a * b for a, b in zip(up, wanted)), math.cos(math.radians(5)), up)

    def assert_names_the_loose_wheel(self, name="right"):
        getattr(self.motors, name + "_motor").grip = 0.6
        with self.assertLogs("rover", "WARNING"):
            self.go(0, 1, 6)
        self.assertEqual(self.fault(), name)

    def go(self, x, y, seconds, speed=0.35):
        end = self.now + seconds
        while self.now < end:
            self.rover.drive(x, y, speed)
            self.rover._apply_drive()
            self.rover._track()
            self.now += self.random.uniform(0.05, 0.1)

    def fault(self):
        return self.rover.state()["bad_wheel"]

    def weaken(self, motor, part):
        """Make a motor turn more slowly than it is asked to."""
        run = simulator.Motor.run
        motor.run = lambda speed: run(motor, speed * part)

    def test_good_wheels(self):
        for x, y in ((1, 0), (0, 1), (0, -1), (0.5, 1), (-0.5, 1), (0.5, -1), (-1, 0), (0, 1)):
            for speed in (0.2, 0.35, 0.6):
                self.go(x, y, 6, speed)
                self.assertIsNone(self.fault(), (x, y, speed))
                self.go(0, 0, 1)

    def test_loose_wheel_slips(self):
        for name in ("left", "right"):
            for way in (1, -1):
                for turn in (1, -1):
                    with self.subTest(wheel=name, way=way, turn=turn):
                        self.motors = simulator.Drive()
                        self.make(self.gyroscope)
                        getattr(self.motors, name + "_motor").grip = 0.6
                        self.go(turn, 0, 2.5)
                        self.assertIsNone(self.fault())
                        with self.assertLogs("rover", "WARNING") as logs:
                            self.go(0, way, 6)
                        self.assertEqual(self.fault(), name)
                        self.assertEqual(len(logs.output), 1)
                        self.assertIn(name, logs.output[0])

    def test_learns_from_a_short_or_gentle_turn(self):
        for thumb, seconds in ((1, 1.6), (-1, 1.6), (0.7, 2), (0.4, 3), (-0.4, 3)):
            for seed in range(20):  # The wheels are read at different moments each time.
                with self.subTest(thumb=thumb, seed=seed):
                    self.random.seed(seed)
                    self.motors = simulator.Drive()
                    self.make(self.gyroscope)
                    self.assertEqual(self.check(), "turn")
                    self.go(thumb, 0, seconds, 0.2)
                    self.assertEqual(self.check(), "ready")
                    self.assert_up(self.rover._wheel_check.up, (0.6, 0, -0.8))
        self.go(0, 0, 1)
        self.assert_names_the_loose_wheel()

    def test_still_knows_after_a_restart(self):
        self.go(1, 0, 1.6, 0.2)
        self.assert_up(self.saved(), (0.6, 0, -0.8))
        for name in ("left", "right"):
            with self.subTest(wheel=name):
                self.motors = simulator.Drive()
                self.make(self.gyroscope, remember=True)
                self.assertEqual(self.check(), "ready")
                self.assert_names_the_loose_wheel(name)

    def test_must_stand_still_after_every_start(self):
        self.go(1, 0, 1.6, 0.2)
        self.saved()
        self.rover = Rover(drive=self.motors, gyro=self.gyroscope, gyro_file=self.file)
        self.assertEqual(self.check(), "still")
        self.go(1, 0, 3)
        self.assertEqual(self.check(), "still")
        self.go(0, 0, 4)
        self.assertEqual(self.check(), "ready")

    def test_learns_again_when_turned_round(self):
        self.go(1, 0, 1.6, 0.2)
        self.saved()
        self.make(self.turned_round, remember=True)
        self.assertEqual(self.check(), "ready")  # Only a turn can show that it isn't.
        self.go(1, 0, 1.6, 0.2)
        self.assertEqual(self.check(), "turn")
        self.motors.right_motor.grip = 0.6
        self.go(0, 1, 6)
        self.assertIsNone(self.fault())  # While it isn't sure, it blames neither.
        self.motors.right_motor.grip = 1.0
        self.go(0, 0, 1)
        self.go(1, 0, 3, 0.2)
        self.assertEqual(self.check(), "ready")
        self.assert_up(self.saved(), (-0.6, 0, 0.8))
        self.assert_names_the_loose_wheel()

    def test_one_push_changes_nothing(self):
        self.go(1, 0, 1.6, 0.2)
        before = self.saved()
        self.rover._gyro = self.turned_round  # As if someone twisted the robot the other way.
        self.go(0, 0, 0.5)
        self.go(1, 0, 1.6, 0.2)
        self.assertEqual(self.check(), "turn")
        self.rover._gyro = self.gyroscope
        self.go(0, 0, 0.5)
        self.go(1, 0, 1.6, 0.2)
        self.assertEqual(self.check(), "ready")
        self.assertEqual(self.saved(), before)
        self.go(0, 0, 1)
        self.assert_names_the_loose_wheel()

    def test_unsure_drops_only_the_slipping_warning(self):
        self.go(1, 0, 1.6, 0.2)
        self.go(0, 0, 1)
        self.assert_names_the_loose_wheel()
        self.rover._gyro = self.turned_round
        self.go(0, 0, 4)
        self.assertEqual(self.fault(), "right")
        self.go(1, 0, 1.6, 0.2)
        self.assertEqual((self.check(), self.fault()), ("turn", None))

        self.motors = simulator.Drive()
        self.make(self.gyroscope)
        self.go(1, 0, 1.6, 0.2)
        self.go(0, 0, 1)
        self.weaken(self.motors.right_motor, 0.6)
        with self.assertLogs("rover", "WARNING"):
            self.go(0, 1, 6)
        self.rover._gyro = self.turned_round
        self.go(0, 0, 4)
        self.go(1, 0, 1.6, 0.2)
        # The counters found this one, and they need no gyroscope.
        self.assertEqual((self.check(), self.fault()), ("turn", "right"))

    def test_ignores_a_damaged_file(self):
        for contents in (b"", b"oops", b"\xff", b"[]", b"{}", b'{"up": 1}', b'{"up": [0, 1]}', b'{"up": [0, 0, 0]}',
                         b'{"up": [NaN, 0, 1]}', b'{"up": [0, 0, 1' + b"0" * 400 + b"]}", b'{"up": [0, 0, "up"]}'):
            with self.subTest(contents=contents[:30]):
                self.file.write_bytes(contents)
                self.motors = simulator.Drive()
                with self.assertLogs("rover", "WARNING") as logs:
                    self.make(self.gyroscope, remember=True)
                self.assertEqual(len(logs.output), 1)
                self.assertEqual(self.check(), "turn")
                self.go(1, 0, 1.6, 0.2)
                self.assertEqual(self.check(), "ready")
                self.assert_up(self.saved(), (0.6, 0, -0.8))

    def test_saving_never_holds_up_the_motors(self):
        started, let_go, saved = threading.Event(), threading.Event(), []
        self.addCleanup(let_go.set)

        def slow(path, contents):
            started.set()
            saved.append(let_go.wait(2))  # False if nothing went on in the meantime.

        with mock.patch("rover.robot.save_file", slow):
            self.go(1, 0, 1.6, 0.2)  # This does the work of the motors' own thread.
            self.assertTrue(started.wait(5))
            self.go(0, 0, 0.2)
            self.assertEqual(self.motors.right_motor._speed, 0)
            let_go.set()
            self.finish_saving()
        self.assertEqual(saved, [True])

    def test_a_full_card_changes_nothing_else(self):
        with mock.patch("rover.robot.save_file", side_effect=OSError("full")), self.assertLogs("rover", "ERROR") as logs:
            self.go(1, 0, 4, 0.2)
            self.saved()
        self.assertEqual(len(logs.output), 1)
        self.assertEqual((self.check(), self.rover.state()["problems"]), ("ready", {}))

    def test_held_motors_teach_nothing(self):
        for motor in (self.motors.left_motor, self.motors.right_motor):
            self.weaken(motor, 0.1)
        self.go(1, 0, 6, 0.2)
        self.assertEqual(self.check(), "turn")

    def test_message_goes_away_once_fixed(self):
        self.motors.right_motor.grip = 0.5
        self.go(1, 0, 2.5)
        with self.assertLogs("rover", "WARNING"):
            self.go(0, 1, 6)
        self.go(0, 0, 60)
        self.assertEqual(self.fault(), "right")  # Standing still proves nothing.
        self.motors.right_motor.grip = 1.0
        self.go(0, 1, 6)
        self.assertIsNone(self.fault())

    def test_slow_motor_needs_no_gyroscope(self):
        for name in ("left", "right"):
            for x, y in ((0, 1), (0, -1), (0.4, 1), (-0.4, 1)):
                for part in (0.6, 0):
                    with self.subTest(wheel=name, x=x, y=y, part=part):
                        self.motors = simulator.Drive()
                        self.make(None)
                        self.weaken(getattr(self.motors, name + "_motor"), part)
                        with self.assertLogs("rover", "WARNING"):
                            self.go(x, y, 8)
                        self.assertEqual(self.fault(), name)

    def test_both_held_back_blames_neither(self):
        for motor in (self.motors.left_motor, self.motors.right_motor):
            self.weaken(motor, 0)
        self.go(0, 1, 10)
        self.assertIsNone(self.fault())

    def test_short_taps_and_wheels_off_the_floor(self):
        self.motors.right_motor.grip = 0.5
        self.go(1, 0, 2.5)
        for _ in range(20):
            self.go(0, 1, 0.4)
            self.go(0, 0, 0.5)
        self.assertIsNone(self.fault())
        self.motors = simulator.Drive()
        self.make(self.gyroscope)
        self.motors.left_motor.grip = self.motors.right_motor.grip = 0  # Nothing turns the robot.
        for x, y in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            self.go(x, y, 6)
        self.assertIsNone(self.fault())

    def test_broken_gyroscope_changes_nothing_else(self):
        self.rover._gyro = mock.Mock(side_effect=OSError("loose cable"))
        with self.assertLogs("rover", "ERROR") as logs:
            self.go(1, 0, 3)
            self.go(0, 1, 6)
        self.assertEqual(len(logs.output), 1)  # Not once for every reading.
        self.assertIsNone(self.fault())
        self.assertEqual(self.check(), "failed")
        self.assertGreater(self.rover.state()["speed"], 0)
        self.assertGreater(math.hypot(*self.rover.state()["pose"][:2]), 0.5)
        self.assertEqual(self.rover.state()["problems"], {})

    def test_asleep_leaves_the_gyroscope_alone(self):
        self.rover._gyro = mock.Mock(return_value=(0, 0, 0))
        self.rover._asleep = True
        self.go(0, 1, 5)
        self.rover._gyro.assert_not_called()

    def test_no_gyroscope(self):
        self.make(None)
        self.go(1, 0, 3)
        self.assertEqual(self.check(), "none")

    def test_no_wheels(self):
        self.assertIsNone(Rover().state()["bad_wheel"])
        self.assertIsNone(Rover().state()["slip_check"])


if __name__ == "__main__":
    unittest.main()
