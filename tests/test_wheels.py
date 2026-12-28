"""Does the robot notice a wheel that isn't keeping up? No robot is needed."""

import math
import random
import statistics
import unittest
from unittest import mock

from rover import simulator
from rover.robot import TURN_SCALE, Rover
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


class Practice(unittest.TestCase):
    """Drives the practice robot by a pretend clock, so that this takes no time."""

    gyro_scale = 1.0  # A real gyroscope says a little too much or too little.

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
        spin = self.motors.gyroscope()[2] * self.gyro_scale
        return [part * spin + offset + self.random.gauss(0, 0.3)
                for part, offset in ((0.6, 6.0), (0.0, -1.5), (-0.8, -9.0))]

    def go(self, x, y, seconds, speed=0.35):
        end = self.now + seconds
        while self.now < end:
            self.rover.drive(x, y, speed)
            self.rover._apply_drive()
            self.rover._track()
            self.wait(self.random.uniform(0.05, 0.1))

    def wait(self, seconds):
        self.now += seconds


class WheelTest(Practice):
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


class MapTest(Practice):
    """Does the map know which way the robot faces, even when a wheel slips?"""

    def setUp(self):
        self.really = (0.0, 0.0, 0.0)  # Metres forward, metres left, radians left.
        super().setUp()

    def wait(self, seconds):
        """Work out where the robot really goes, which the counters can't see."""
        left, right = (motor._speed * motor.grip * seconds
                       for motor in (self.motors.left_motor, self.motors.right_motor))
        x, y, heading = self.really
        turned = (right - left) / self.motors.wheel_separation
        middle = heading + turned / 2
        far = (left + right) / 2
        self.really = (x + far * math.cos(middle), y + far * math.sin(middle), heading + turned)
        super().wait(seconds)

    def get_ready(self):
        """Learn which way up the gyroscope is, then start a new map."""
        self.go(1, 0, 3)
        self.start_again()

    def start_again(self):
        self.go(0, 0, 12)
        self.rover.reset_map()
        self.really = (0.0, 0.0, 0.0)

    def wrong(self):
        """How far out the map is, in centimetres and in degrees."""
        x, y, heading = self.rover._pose
        real_x, real_y, real_heading = self.really
        return math.hypot(x - real_x, y - real_y) * 100, abs(math.degrees(heading - real_heading))

    def lap(self, left=1.0, right=1.0, turning=1.0, speed=0.35):
        """Drive round a square with 1 m sides. The numbers are how well each wheel grips."""
        for _ in range(4):
            for x, y, grip, seconds in (
                (0, 1, 1.0, 1 / (speed * self.motors.max_motor_speed)),
                (-1, 0, turning, math.pi / 2 / (speed * TURN_SCALE * self.motors.max_robot_angular_speed)),
            ):
                self.motors.left_motor.grip, self.motors.right_motor.grip = left * grip, right * grip
                self.go(x, y, seconds, speed)
                self.go(0, 0, 0.3)
        self.go(0, 0, 2)

    def counted(self):
        """How far the counters say the robot has turned since it was made, in radians."""
        return (self.motors.right_motor.distance - self.motors.left_motor.distance) / self.motors.wheel_separation

    def test_square(self):
        for grips in ({}, {"right": 0.97}, {"left": 0.97}, {"right": 0.95}, {"turning": 0.9},
                      {"right": 0.97, "turning": 0.9}):
            laps = []
            for seed in range(9):
                self.random = random.Random(seed)
                self.gyro_scale = self.random.uniform(0.98, 1.02)
                self.motors = simulator.Drive()
                self.make(self.gyroscope)
                self.get_ready()
                self.lap(**grips)
                laps.append(self.wrong())
            with self.subTest(grips=grips):
                # One unlucky lap may be a little worse, so go by the middle one.
                far, turned = map(statistics.median, zip(*laps))
                self.assertLess(far, 10)
                self.assertLess(turned, 10)

    def test_without_a_gyroscope_the_counters_say_it_all(self):
        self.make(None)
        self.motors.right_motor.grip = 0.9
        for x, y in ((1, 0), (0.4, 1), (0, -1), (-1, 0)):
            self.go(x, y, 3)
        self.go(0, 0, 3)
        self.assertAlmostEqual(self.rover._pose[2], self.counted(), places=6)

    def test_counters_until_the_gyroscope_is_ready(self):
        self.motors.right_motor.grip = 0.9
        self.go(0.3, 1, 6)  # Nobody has turned on the spot yet, so which way is up isn't known.
        self.go(0, 0, 3)
        self.assertAlmostEqual(self.rover._pose[2], self.counted(), places=6)

    def test_standing_still_turns_nothing(self):
        self.get_ready()
        resting = self.gyroscope
        self.rover._gyro = lambda: [part + 1.5 for part in resting()]  # It drifts as it warms up.
        self.go(0, 0, 600)
        self.assertLess(self.wrong()[1], 0.001)

    def test_being_moved_does_not_spoil_the_resting_value(self):
        self.get_ready()
        resting = self.gyroscope
        self.rover._gyro = lambda: [part + self.random.uniform(0, 40) for part in resting()]
        self.go(0, 0, 8)  # Someone picks it up and turns it about.
        self.rover._gyro = resting
        self.go(0, 0, 4)
        for learned, real in zip(self.rover._wheel_check._offset, (6.0, -1.5, -9.0)):
            self.assertAlmostEqual(learned, real, delta=0.6)

    def test_rolling_on_after_a_stop(self):
        self.get_ready()
        self.motors.left_motor.grip = self.motors.right_motor.grip = 0.5
        self.go(1, 0, 1)
        with mock.patch.object(self.motors, "stop"):  # It takes a moment to come to a stop.
            self.go(0, 0, 0.35)
        self.motors.stop()
        self.go(0, 0, 3)
        self.assertLess(self.wrong()[1], 4)

    def test_long_gap_between_readings(self):
        self.get_ready()
        self.go(1, 0, 1)
        self.motors.stop()
        self.wait(2)  # Something held the program up, and the robot didn't turn all that time.
        self.go(1, 0, 0.1)
        self.go(0, 0, 3)
        self.assertLess(self.wrong()[1], 10)

    def test_gyroscope_breaks_on_the_way(self):
        self.get_ready()
        self.go(1, 0, 1)
        self.rover._gyro = mock.Mock(side_effect=OSError("loose cable"))
        with self.assertLogs("rover", "ERROR"):
            self.lap()
        far, turned = self.wrong()
        self.assertLess(far, 5)
        self.assertLess(turned, 12)  # The counters move in steps, each worth 8 degrees.
        self.assertEqual(self.rover.state()["problems"], {})


if __name__ == "__main__":
    unittest.main()
