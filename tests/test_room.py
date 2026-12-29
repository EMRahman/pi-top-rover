"""Tests the practice robot's room: what stops the robot, what it sees, and how that is drawn."""

import colorsys
import math
import random
import re
import time
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from rover import simulator
from rover.balls import BALL, COLOURS
from rover.room import ROBOT_SIZE, Box, Eye, in_order


class RoomTest(unittest.TestCase):
    """Drives by a pretend clock, so that this takes no time."""

    def setUp(self):
        self.now = 100.0
        for name, fake in (("monotonic", lambda: self.now), ("sleep", lambda seconds: None)):
            patch = mock.patch("time." + name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        self.person = simulator.Person()
        self.balls = {"pink": simulator.Ball("#e8506e", (1.0, 0.35)), "blue": simulator.Ball("#1b3f9c", (1.3, -0.3))}
        self.room = simulator.Room(self.person, self.balls)
        self.motors = simulator.Drive(self.room)
        self.mount = simulator.PanTilt()
        self.camera = simulator.Camera(self.mount, self.motors, self.room)

    def go(self, seconds, forward=0.0, turn=0.0):
        self.motors.robot_move(forward, turn)
        for _ in range(round(seconds / 0.05)):
            self.now += 0.05
            self.motors.where()
        self.motors.stop()

    def put(self, x, y, degrees=0):
        self.motors.put(x, y, math.radians(degrees))

    def counted(self):
        return self.motors.left_motor.distance, self.motors.right_motor.distance

    def sees(self):
        return simulator.pretend_distance(self.motors, self.room)

    # --- Getting about ------------------------------------------------------

    def test_furniture_stops_it_and_it_can_get_away_again(self):
        self.go(10, forward=0.25)  # Far enough for 2.5 m, but the cupboard is 2 m away.
        x, y, heading = self.motors.where()
        self.assertAlmostEqual(x, 2.0 - ROBOT_SIZE, delta=0.021)
        self.assertEqual((y, heading), (0, 0))
        for counted in self.counted():  # The wheels are held as well, or the map would go through the wall.
            self.assertAlmostEqual(counted, x, delta=0.03)
        before = self.counted()
        self.go(2, forward=0.25)
        self.assertEqual(self.counted(), before)
        self.go(4, turn=1.0)  # It can turn there,
        self.assertAlmostEqual(self.motors.where()[2], 4.0, delta=0.01)
        self.put(x, y)
        self.go(2, forward=-0.25)  # and drive back.
        self.assertAlmostEqual(self.motors.where()[0], x - 0.5, delta=0.02)

    def test_a_long_time_between_looks_does_not_take_it_through_a_wall(self):
        self.motors.robot_move(0.4, 0)
        self.now += 60
        self.assertLess(self.motors.where()[0], 2.0)

    def test_it_never_gets_into_anything(self):
        chance = random.Random(4)
        for _ in range(150):
            self.go(chance.uniform(0.3, 3), chance.uniform(-0.4, 0.4), chance.uniform(-2, 2))
            x, y, _ = self.motors.where()
            self.assertGreaterEqual(self.room.gap(x, y), ROBOT_SIZE)
            self.assertTrue(-2 < x < 2.4 and -2 < y < 3.2, (x, y))

    def test_through_the_door_and_under_the_table(self):
        self.put(0.7, 1.5, 90)
        self.go(4, forward=0.25)
        self.assertAlmostEqual(self.motors.where()[1], 2.5, delta=0.02)
        self.put(0.4, -1.25, 180)
        self.go(4, forward=0.25)
        self.assertAlmostEqual(self.motors.where()[0], -0.6, delta=0.02)
        self.put(0.4, -1.0, 180)  # A leg of the table is in the way here.
        self.go(4, forward=0.25)
        self.assertGreater(self.motors.where()[0], 0.05)

    def test_someone_who_walks_up_to_it_is_in_the_way(self):
        self.person.place = lambda: (0.15, 0.0)
        self.go(2, forward=0.25)
        self.assertEqual(self.motors.where()[0], 0)
        self.go(2, forward=-0.25)
        self.assertAlmostEqual(self.motors.where()[0], -0.5, delta=0.02)

    def test_a_new_map_leaves_the_robot_where_it_is(self):
        rover = simulator.connect()
        rover._drive.put(1, 0.2, 0.3)
        rover.reset_map()
        self.assertEqual(rover._drive.where(), (1, 0.2, 0.3))
        self.assertEqual(rover._pose, (0, 0, 0))

    # --- What it sees -------------------------------------------------------

    def test_distance_sensor(self):
        for name, where, distance in (
                ("cupboard", (0, 0, 0), 1.95), ("sofa", (0, 0, 180), 1.2), ("wall", (0, 1, 90), 0.85),
                ("through the door", (0.7, 1.5, 90), 1.65), ("under the table", (0.3, -1.25, 180), None),
                ("a leg of the table", (0.3, -0.98, 180), 0.2), ("bookcase", (1.4, -1, -90), 0.67)):
            with self.subTest(name):
                self.put(*where)
                self.assertEqual(self.sees(), distance)
        self.put(0, 0)
        self.person.place = lambda: (1.4, 0.1)
        self.assertEqual(self.sees(), 1.25)
        self.balls["blue"].place = lambda: (0.4, 0.0)
        self.assertEqual(self.sees(), 0.33)

    def found(self):
        return {colour for colour, _ in self.camera.picture(0)[1]}

    def test_balls_behind_something_are_not_seen(self):
        self.assertEqual(self.found(), {"pink", "blue"})
        self.balls["pink"].place = lambda: (2.38, 0.0)  # Behind the cupboard.
        self.balls["blue"].place = lambda: (1.0, 2.5)  # In the hall.
        self.assertEqual(self.found(), set())
        self.put(-0.8, 1.2, 36)
        self.assertEqual(self.found(), set())  # The wall is in between.
        self.put(0.7, 1.2, 75)
        self.assertEqual(self.found(), {"blue"})  # It is seen through the door.

    def test_someone_goes_out_of_the_door(self):
        self.person.since = self.now
        seen = []
        for _ in range(42):
            x, y = self.person.place()
            self.put(0, 0, math.degrees(math.atan2(y, x)))  # Looking the right way,
            seen.append(bool(self.camera.faces()))
            self.now += 1
        self.assertTrue(all(seen[:26]) and all(seen[38:]), seen)
        self.assertFalse(any(seen[29:36]), seen)  # but the wall hides them.

    def test_people_and_balls_do_not_go_through_things(self):
        self.person.since = self.now
        balls = simulator.connect().camera.balls.values()
        for _ in range(420):
            self.now += 0.1
            for size, (x, y) in [(simulator.Person.SIZE, self.person.place())] + [(BALL / 2, ball.place()) for ball in balls]:
                self.assertGreaterEqual(min(box.gap(x, y) for box in self.room._in_the_way), size, (x, y))

    # --- Drawing it ---------------------------------------------------------

    def looks(self, count):
        """Many places that the robot can get to, looking every way."""
        chance = random.Random(7)
        while count:
            x, y = chance.uniform(-1.9, 2.3), chance.uniform(-1.9, 3.1)
            if self.room.gap(x, y) >= ROBOT_SIZE:
                count -= 1
                yield x, y, chance.uniform(-180, 180), chance.uniform(-39, 39)

    def test_whatever_is_nearest_is_drawn_last(self):
        chance = random.Random(3)
        for x, y, *_ in self.looks(60):
            at = (x, y, simulator.HEIGHT_OF_LENS)
            boxes = [box for _, _, box in in_order([(box.low, box.high, box) for box in self.room.boxes], at)]
            self.assertEqual(len(boxes), len(self.room.boxes))
            for _ in range(60):
                ray = [chance.gauss(0, 1) for _ in range(3)]
                hits = [away for away in (box.hit(at, ray) for box in boxes) if away is not None]
                if hits:
                    self.assertAlmostEqual(hits[-1], min(hits), msg=(at, ray))

    def test_things_that_overlap_are_still_all_drawn(self):
        things = [((0, 0, 0), (1, 1, 1), name) for name in "abc"]
        self.assertEqual({name for *_, name in in_order(things, (5, 5, 5))}, set("abc"))

    def test_every_picture_can_be_drawn_and_holds_nothing_the_colour_of_a_ball(self):
        self.balls.clear()
        self.person.place = lambda: (1.4, 0.3)
        colours = set()
        for x, y, degrees, tilt in self.looks(80):
            self.put(x, y, degrees)
            self.mount.tilt_servo._from = self.mount.tilt_servo._target = tilt
            picture = self.camera.frame(0)[1]
            ET.fromstring(picture)
            self.assertNotRegex(picture, rb"nan|inf")
            colours.update(re.findall(rb'fill="#(\w{6})"', picture))
        self.assertGreater(len(colours), 30)
        for paint in colours:
            hue, strength, brightness = colorsys.rgb_to_hsv(*(part / 255 for part in bytes.fromhex(paint.decode())))
            for name, ball in COLOURS.items():
                low, high = ball["hue"]
                same_hue = (hue * 360 - low) % 360 <= (high - low) % 360
                self.assertFalse(same_hue and strength * 100 >= ball["strength"] and brightness * 100 >= ball["brightness"],
                                 "{} looks like the {} ball".format(paint, name))

    def test_places_in_the_picture(self):
        eye = Eye(0, 0, 0.12, 0, 0)
        self.assertEqual(eye.spot((2, 0, 0.12))[:2], (320, 240))
        self.assertLess(eye.spot((2, 0.5, 0.12))[0], 320)  # Left is left,
        self.assertLess(eye.spot((2, 0, 0.5))[1], 240)  # and up is up.
        self.assertIsNone(eye.spot((-1, 0, 0.12)))
        up = Eye(0, 0, 0.12, 0, math.radians(20)).spot((2, 0, 0.12 + 2 * math.tan(math.radians(20))))
        self.assertAlmostEqual(up[1], 240)  # Looking up by 20 degrees, that is in the middle.

    def test_only_the_part_in_front_of_the_lens_is_drawn(self):
        behind = Box((-2, -1, 0), (-1, 1, 1), "#808080")
        self.assertEqual(behind.draw(Eye(0, 0, 0.5, 0, 0)), "")
        around = [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)]
        self.assertEqual(Eye(0, 0, 0.5, 0, 0).shape([around], "#808080").count("L"), 3)


class BumpTest(unittest.TestCase):
    def test_the_map_agrees_with_the_room_after_a_bump(self):
        rover = simulator.connect()
        rover.auto_stop = False
        rover._drive.put(1.6, 0)
        rover.start()
        self.addCleanup(rover.close)
        for number in range(60):
            rover.drive(0, 1, 0.6, "page", number, 1)
            time.sleep(0.05)
        state = rover.state()
        self.assertLess(rover._drive.where()[0], 2.0 - ROBOT_SIZE + 0.001)
        self.assertAlmostEqual(state["pose"][0], rover._drive.where()[0] - 1.6, delta=0.04)
        self.assertAlmostEqual(state["speed"], 0)
        self.assertIsNone(state["bad_wheel"])  # The wall held it, not a loose wheel.


if __name__ == "__main__":
    unittest.main()
