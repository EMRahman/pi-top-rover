"""Tests for choosing a ball and steering to it. No robot, camera or OpenCV needed.

The part that finds coloured patches in a picture needs OpenCV. To try that: tests/try_balls.py.
"""

import colorsys
import math
import unittest

from rover.balls import (BALL, COLOURS, LENS_TO_FRONT, MISSES, SENSOR_QUIET, SIGHTINGS, BallChase, place)
from rover.robot import GUIDE, LENS, PAN_LIMIT, SLOW

STOP_AT = 0.24  # metres; about where Auto-stop holds the robot at Slow.


def picture_of(ahead, left, up=BALL / 2, across=BALL, look=(0.0, 0.0), guide=GUIDE, lens=LENS):
    """The box round a ball this far ahead and left of the lens. It works like project() on the page."""
    fx, fy, cx, cy, k1, k2, p1, p2, k3 = lens
    pan, nod = math.radians(look[0]), math.radians(look[1] + guide["tilt"])
    forward, side = ahead * math.cos(pan) + left * math.sin(pan), ahead * math.sin(pan) - left * math.cos(pan)
    z = up - guide["height"]
    depth = forward * math.cos(nod) + z * math.sin(nod)
    x, y = side / depth, (forward * math.sin(nod) - z * math.cos(nod)) / depth

    def bend(x, y):
        r = x * x + y * y
        more = 1 + r * (k1 + r * (k2 + r * k3))
        return fx * (x * more + 2 * p1 * x * y + p2 * (r + 2 * x * x)) + cx, fy * (y * more + p1 * (r + 2 * y * y) + 2 * p2 * x * y) + cy

    half = across / 2 / depth
    (west, _), (east, _), (_, north), (_, south) = bend(x - half, y), bend(x + half, y), bend(x, y - half), bend(x, y + half)
    return west / 640, north / 480, (east - west) / 640, (south - north) / 480


class PlaceTest(unittest.TestCase):
    def test_says_where_a_ball_on_the_floor_is(self):
        for away in (0.27, 0.4, 0.7, 1.0, 1.5):
            for degrees in (-28, -10, 0, 15, 28):
                for look in ((0, 0), (degrees, 0), (degrees / 2, 5), (0, -8)):
                    with self.subTest(away=away, degrees=degrees, look=look):
                        angle = math.radians(degrees)
                        found = place(picture_of(away * math.cos(angle), away * math.sin(angle), look=look), look, GUIDE, LENS)
                        self.assertIsNotNone(found)
                        self.assertAlmostEqual(found[0], degrees, delta=0.6)
                        self.assertAlmostEqual(found[1], away - LENS_TO_FRONT - BALL / 2, delta=0.02 + away * 0.05)

    def test_counts_how_far_the_robot_has_turned(self):
        # look also holds the robot's own turning, and that may be more than once round.
        box = picture_of(1.0, 0.0)
        self.assertAlmostEqual(place(box, (500.0, 0.0), GUIDE, LENS)[0], 500, delta=0.6)

    def test_things_that_cannot_be_a_ball_on_the_floor(self):
        for name, box in {
            "up on a wall": picture_of(1.0, 0.0, up=0.4),
            "level with the camera, close by": picture_of(0.5, 0.0, up=0.10),
            "as big as a football": picture_of(1.0, 0.0, up=0.11, across=0.22),
            "three times too big": picture_of(0.8, 0.0, up=0.06, across=0.12),
            "a crumb": picture_of(0.4, 0.0, up=0.007, across=0.014),
        }.items():
            with self.subTest(name):
                self.assertIsNone(place(box, (0.0, 0.0), GUIDE, LENS))


class Pictures:
    """A pretend finder. Its pictures are lists of colours and boxes, as in the practice robot."""

    def find(self, picture, colour):
        return [box for seen, box in picture if seen == colour]


def ball(gap, degrees=0.0, colour="pink"):
    away, angle = gap + LENS_TO_FRONT + BALL / 2, math.radians(degrees)
    return colour, picture_of(away * math.cos(angle), away * math.sin(angle))


class ChaseTest(unittest.TestCase):
    def setUp(self):
        self.chase = BallChase("pink", Pictures())
        self.now = 100.0

    def look(self, *balls, times=1):
        for _ in range(times):
            box = self.chase.look(list(balls), (0.0, 0.0), GUIDE, LENS)
        return box

    def steer(self, sensor=1.5, heading=0.0, after=0.1):
        self.now += after
        return self.chase.steer(heading, sensor, STOP_AT, self.now)

    def doing(self):
        return self.chase.says(True)

    # --- Whether to believe it ----------------------------------------------

    def test_needs_a_few_sightings_in_a_row(self):
        for looks in range(1, SIGHTINGS):
            self.assertIsNone(self.look(ball(1.0)))
            self.assertEqual(self.steer()[:2], (0, 0))
        self.assertIsNone(self.look())  # Not in a row, so begin again.
        for looks in range(1, SIGHTINGS):
            self.assertIsNone(self.look(ball(1.0)))
            self.assertEqual(self.steer()[:2], (0, 0))
        self.assertIsNotNone(self.look(ball(1.0)))
        self.assertGreater(self.steer()[0], 0)

    def test_sightings_must_be_of_the_same_ball(self):
        for degrees in (-20, 20) * SIGHTINGS:  # Specks that come and go.
            self.assertIsNone(self.look(ball(1.0, degrees)))
            self.assertEqual(self.steer()[:2], (0, 0))
        self.look(ball(0.4), times=SIGHTINGS - 1)
        self.assertIsNone(self.look(ball(1.4)))  # The same way, but it can't have gone so far.
        self.assertEqual(self.steer()[:2], (0, 0))

    def test_stops_when_the_ball_is_lost_and_needs_new_sightings(self):
        self.look(ball(1.0), times=SIGHTINGS)
        self.assertGreater(self.steer()[0], 0)
        self.look(times=MISSES - 1)
        self.assertGreater(self.steer()[0], 0)  # One bad picture doesn't matter.
        self.look()
        self.assertEqual(self.steer()[:2], (0, 0))
        self.assertIn("staying still until I see it", self.doing())
        self.look(ball(1.0), times=SIGHTINGS - 1)
        self.assertEqual(self.steer()[:2], (0, 0))
        self.look(ball(1.0))
        self.assertGreater(self.steer()[0], 0)

    def test_never_moves_if_it_never_sees_one(self):
        for _ in range(20):
            self.look()
            self.assertEqual(self.steer(), (0, 0, None))  # Not even the camera.
        self.assertIn("Looking for the pink ball", self.doing())

    def test_goes_only_by_the_colour_that_was_chosen(self):
        for colour in COLOURS:
            with self.subTest(colour):
                self.chase = BallChase(colour, Pictures())
                others = [ball(0.4, 5, other) for other in COLOURS if other != colour]
                self.look(*others, times=SIGHTINGS + 2)
                self.assertEqual(self.steer(), (0, 0, None))
                self.look(ball(1.0, -20, colour), *others, times=SIGHTINGS)
                self.assertLess(self.steer()[1], 0)  # It is on the right.
                self.assertIn("the {} ball".format(colour), self.doing())
        with self.assertRaisesRegex(ValueError, "Choose a pink, blue or green ball"):
            BallChase("purple", Pictures())

    def test_takes_the_nearest_and_stays_with_it(self):
        far, near = ball(1.2, 20), ball(0.6, -12)
        self.assertEqual(self.look(far, near, times=SIGHTINGS), near[1])
        for gap in (1.0, 0.8, 0.5, 0.4):  # Another one rolls up, and gets nearer.
            self.assertEqual(self.look(ball(gap, 20), near), near[1])

    # --- Which way to go ----------------------------------------------------

    def test_turns_towards_the_ball_on_either_side(self):
        for degrees in (12, 20, 28):
            left, right = [], []
            for side, steps in ((1, left), (-1, right)):
                self.chase = BallChase("pink", Pictures())
                self.look(ball(1.0, side * degrees), times=SIGHTINGS)
                steps.extend(self.steer())
            self.assertGreater(left[1], 0)
            self.assertEqual(left[:2], [right[0], -right[1]])

    def test_slower_the_more_it_must_turn_and_never_too_fast_or_backwards(self):
        speeds = []
        for degrees in (0, 8, 16, 24, 30):
            self.chase = BallChase("pink", Pictures())
            self.look(ball(1.0, degrees), times=SIGHTINGS)
            forward, turn, _ = self.steer()
            speeds.append(forward)
            self.assertLessEqual(abs(turn), 0.1)
        self.assertEqual(speeds[0], SLOW)
        self.assertEqual(speeds, sorted(speeds, reverse=True))
        self.assertEqual(speeds[-1], 0)  # So far to the side, it turns on the spot.

    def test_turns_on_the_spot_until_the_ball_is_well_ahead(self):
        self.look(ball(1.0, 30), times=SIGHTINGS)
        moves = [self.steer(heading=heading) for heading in (0, 8, 15, 19, 21)]
        self.assertEqual([forward > 0 for forward, *_ in moves], [False, False, False, False, True])
        self.assertTrue(all(turn > 0 for _, turn, _ in moves))

    def test_goes_by_how_far_it_has_turned_since_the_picture(self):
        self.look(ball(1.0, 10), times=SIGHTINGS)
        self.assertGreater(self.steer(heading=0)[1], 0)
        self.assertEqual(self.steer(heading=10)[1], 0)
        self.assertLess(self.steer(heading=20)[1], 0)

    def test_camera_keeps_the_ball_in_view_and_looks_ahead_again(self):
        self.look(ball(1.0, 28), times=SIGHTINGS)
        pans = [self.steer(heading=heading)[2] for heading in (0, 5, 14, 20, 28)]
        self.assertAlmostEqual(pans[0], 28, delta=1)
        self.assertEqual(pans[1], pans[0])  # It isn't worth turning for so little.
        self.assertEqual(pans[-1], 0)
        self.assertTrue(all(abs(pan) < PAN_LIMIT for pan in pans))

    def test_camera_looks_where_the_ball_was_last_seen_and_no_further(self):
        self.look(ball(0.5, 24), times=SIGHTINGS)
        self.steer()
        self.look(times=MISSES)
        looks = {self.steer()[2] for _ in range(50) if self.look() is None}
        self.assertEqual(len(looks), 1)  # It doesn't look about.
        self.assertAlmostEqual(looks.pop(), 24, delta=1)

    # --- Arriving -----------------------------------------------------------

    def arrive(self, sensor):
        for gap in (0.6, 0.5, 0.42, 0.36, 0.3):
            self.look(ball(gap), times=SIGHTINGS)
            self.assertGreater(self.steer(1.5)[0], 0, gap)
        self.look(ball(0.22), times=1)
        self.assertEqual(self.steer(sensor)[:2], (0, 0))
        self.assertIn("There!", self.doing())

    def test_stops_in_front_even_if_the_sensor_misses_the_ball(self):
        self.arrive(None)  # A ball is small and round, so its echo may not come back.

    def test_stops_when_auto_stop_would_though_the_ball_seems_further(self):
        self.look(ball(0.38), times=SIGHTINGS)
        self.assertGreater(self.steer(0.30)[0], 0)
        self.assertEqual(self.steer(STOP_AT - 0.01)[:2], (0, 0))
        self.assertIn("There!", self.doing())

    def test_stays_until_the_ball_rolls_away_and_then_goes_after_it(self):
        self.arrive(0.22)
        for gap in (0.23, 0.27, 0.29, 0.24):  # It only seems to move, as pictures aren't perfect.
            self.look(ball(gap))
            self.assertEqual(self.steer(gap)[:2], (0, 0), gap)
        for gap in (0.33, 0.42):
            self.look(ball(gap))
            forward = self.steer(gap)[0]
        self.assertGreater(forward, 0)
        self.assertIn("Chasing", self.doing())

    def test_turns_after_a_ball_that_rolls_to_the_side(self):
        self.arrive(0.22)
        for degrees in (9, 18, 27):
            self.look(ball(0.25, degrees))
        forward, turn, _ = self.steer(None)
        self.assertEqual(forward, 0)
        self.assertGreater(turn, 0)

    def test_waits_when_something_else_is_in_the_way(self):
        self.look(ball(1.0), times=SIGHTINGS)
        self.assertGreater(self.steer(0.5)[0], 0)
        self.assertEqual(self.steer(0.2)[:2], (0, 0))
        self.assertIn("Something is between me and the pink ball", self.doing())
        self.assertEqual(self.steer(STOP_AT + 0.03)[:2], (0, 0))  # It needs a bit more room, or it would start and stop.
        self.assertGreater(self.steer(0.6)[0], 0)

    def test_a_sensor_that_goes_quiet_up_close_does_not_mean_all_clear(self):
        self.look(ball(1.0), times=SIGHTINGS)
        self.steer(0.2)
        self.assertEqual(self.steer(None)[:2], (0, 0))
        self.assertEqual(self.steer(None, after=SENSOR_QUIET * 0.8)[:2], (0, 0))
        self.assertGreater(self.steer(None, after=SENSOR_QUIET * 0.4)[0], 0)  # By now it has been taken away.


class ColourTest(unittest.TestCase):
    """The ranges at the top of balls.py, with colours measured in a photo of the balls."""

    def counted_as(self, *paint):
        hue, strength, brightness = colorsys.rgb_to_hsv(*(part / 255 for part in paint))
        names = []
        for name, want in COLOURS.items():
            first, last = want["hue"]
            inside = first <= hue * 360 <= last if first <= last else hue * 360 >= first or hue * 360 <= last
            if inside and strength * 100 >= want["strength"] and brightness * 100 >= want["brightness"]:
                names.append(name)
        return names

    def test_the_real_balls_in_the_photo(self):
        for name, paints in {"pink": [(194, 65, 54), (208, 65, 54), (235, 80, 120)], "blue": [(10, 40, 97), (12, 44, 107)],
                             "green": [(18, 167, 95), (19, 178, 96)]}.items():
            for paint in paints:
                for light in (1.0, 0.6, 0.35):
                    with self.subTest(name, paint=paint, light=light):
                        self.assertEqual(self.counted_as(*(part * light for part in paint)), [name])

    def test_other_things_in_a_room(self):
        for name, paint in {"carpet": (194, 180, 164), "cardboard": (104, 71, 38), "light skin": (230, 180, 153),
                            "darker skin": (150, 100, 75), "pine": (200, 150, 100), "a dark table": (122, 74, 48),
                            "black": (20, 20, 22), "a white wall": (235, 235, 230)}.items():
            with self.subTest(name):
                self.assertEqual(self.counted_as(*paint), [])


if __name__ == "__main__":
    unittest.main()
