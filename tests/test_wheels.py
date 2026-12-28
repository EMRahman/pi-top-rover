"""Does the robot notice a wheel that isn't keeping up? No robot is needed."""

import math
import random
import unittest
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
        self.random = random.Random(1)
        self.motors = simulator.Drive()
        self.make(self.gyroscope)

    def make(self, gyro):
        self.rover = Rover(drive=self.motors, gyro=gyro)
        self.go(0, 0, 4)

    def gyroscope(self):
        """Fixed on at an angle and upside down, and never quite 0, like a real one."""
        spin = self.motors.gyroscope()[2]
        return [part * spin + offset + self.random.gauss(0, 0.3)
                for part, offset in ((0.6, 6.0), (0.0, -1.5), (-0.8, -9.0))]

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
        self.assertGreater(self.rover.state()["speed"], 0)
        self.assertGreater(math.hypot(*self.rover.state()["pose"][:2]), 0.5)
        self.assertEqual(self.rover.state()["problems"], {})

    def test_asleep_leaves_the_gyroscope_alone(self):
        self.rover._gyro = mock.Mock(return_value=(0, 0, 0))
        self.rover._asleep = True
        self.go(0, 1, 5)
        self.rover._gyro.assert_not_called()

    def test_no_wheels(self):
        self.assertIsNone(Rover().state()["bad_wheel"])


if __name__ == "__main__":
    unittest.main()
