"""Tests that the robot is safe while it drives by itself. No robot, camera or OpenCV needed.

They chase a ball in the practice room, and break one thing at a time.
"""

import http.client
import json
import math
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from rover import robot, simulator
from rover.pin import Pin
from rover.robot import DRIVE_TIMEOUT, SLOW, STOPPED, TURN_SCALE, AsleepError, BusyError, CameraFeed, Gauge, Rover
from rover.selfdrive import SelfDriving
from rover.server import make_server
from rover.wheels import WheelCheck
from tests.test_rover import FakeImage

SOON = 0.4  # Seconds in which the wheels must stop when told to: a command takes the motors 0.1.
TIMED_OUT = DRIVE_TIMEOUT + SOON  # The same when nothing tells them, and they have to notice.
FAR = (1.5, 0.1)  # Where a ball is out of reach during a test. Metres ahead and left.


class Page:
    """What a page does: it chooses, presses Go, and keeps saying that it is still here."""

    def __init__(self, test, what="pink", go=True):
        self.driving = test.rover.self_driving
        self.open = True
        self.over = False
        self.again = go and what  # Until Go. If a busy computer makes it miss its turn, it chooses again, as the page does.
        self.number = self.driving.choose(what)
        threading.Thread(target=self._tell, daemon=True).start()
        test.addCleanup(self.close)
        if go:
            test.wait_for(lambda: test.news()["outline"], message="it didn't see the ball")
            self.again = None
            self.go()

    def _tell(self):
        while self.open:
            self.over = not self.driving.still_here(self.number)
            if self.over and self.again:
                self.number = self.driving.choose(self.again)
            time.sleep(0.1)

    def go(self):
        self.driving.go(self.number)

    def close(self):
        self.open = False


class RoomTest(unittest.TestCase):
    def setUp(self):
        self.rover = simulator.connect()
        self.motors = self.rover._drive
        self.commands = []  # When, and what the motors were told: forward and turn. (0, 0) is a stop.
        self.commanders = set()
        move = self.motors.robot_move

        def told(forward, turn):
            self.commands.append((time.monotonic(), forward, turn))
            self.commanders.add(threading.current_thread())
            return move(forward, turn)

        self.motors.robot_move = told
        for name, where in (("pink", FAR), ("blue", (0.9, -0.3)), ("green", (0.9, 0.45))):
            self.put(name, where)
        self.rover.start()
        self.addCleanup(self.rover.close)
        self.wait_for(lambda: self.rover._wheels_stopped() and self.rover.distance.seen)
        self.commands.clear()

    def put(self, colour, where):
        """Put a ball somewhere: metres ahead and left of where the robot started. None: nowhere to be seen."""
        self.rover.camera.balls[colour].place = lambda: where or (-3, 0)

    def wait_for(self, check, seconds=3.0, message="took too long"):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, message)
            time.sleep(0.005)

    def set(self, where, **constants):
        for name, value in constants.items():
            patch = mock.patch.object(where, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def news(self):
        return self.rover.state()["self_driving"]

    def speeds(self):
        return self.motors.left_motor._speed, self.motors.right_motor._speed

    def chase(self, **options):
        page = Page(self, **options)
        self.wait_for(lambda: self.speeds()[0] > 0, message="it didn't set off")
        return page

    def assert_ends(self, page, why, within=SOON, stays=0.5):
        """The wheels stop in time, and nothing but a new press of Go sets them off again."""
        self.wait_for(lambda: self.speeds() == (0, 0), within, "the wheels didn't stop in time")
        self.wait_for(lambda: not self.news()["going"], within)
        self.assertRegex(self.news()["ended"]["why"], why)
        self.assertEqual(self.news()["ended"]["number"], page.number)
        self.assert_stays_still(page, stays)

    def assert_stays_still(self, page, stays=0.5):
        time.sleep(0.1)  # For a command that is still under way.
        told = len(self.commands)
        with self.assertRaises(BusyError):
            page.go()  # The same request again, late.
        time.sleep(stays)  # The page goes on saying that it is here, and the ball is still in view.
        self.assertEqual([command for command in self.commands[told:] if command[1:] != (0, 0)], [])
        self.assertEqual(self.speeds(), (0, 0))
        self.assertTrue(page.over or not page.open)


class ChaseTest(RoomTest):
    """What it is for: getting to the ball."""

    def gap(self, colour="pink"):
        x, y, _ = self.motors.where()
        ball_x, ball_y = self.rover.camera.balls[colour].place()
        return math.hypot(ball_x - x, ball_y - y) - 0.07

    def aside(self, colour="pink"):
        x, y, heading = self.motors.where()
        ball_x, ball_y = self.rover.camera.balls[colour].place()
        return math.degrees(math.atan2(ball_y - y, ball_x - x) - heading)

    def test_wheels_stay_still_until_go_but_the_ball_is_outlined(self):
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["outline"])
        self.assertEqual(self.news()["says"], "I can see the pink ball.")
        time.sleep(1)
        news = self.news()
        self.assertEqual((news["going"], news["what"], news["problem"], news["warning"]), (False, "pink", None, None))
        x, y, width, height, followed = news["outline"]["boxes"][0]
        across, down = (x + width / 2) * 640, (y + height / 2) * 480
        self.assertAlmostEqual(across, 320 - math.tan(math.atan2(FAR[1], FAR[0])) * simulator.FOCAL, delta=2)
        self.assertGreater(down, 240)  # Below level.
        self.assertFalse(followed)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.rover._wanted_look, (0, 0))  # Nor does the camera move.
        page.go()
        self.wait_for(lambda: self.speeds()[0] > 0)
        self.wait_for(lambda: self.news()["outline"]["boxes"][0][4])  # Now it is the one being followed.

    def test_goes_to_the_ball_and_after_it_when_it_rolls_away(self):
        self.put("pink", (0.55, 0.12))
        self.chase()
        self.wait_for(lambda: self.news()["says"] == "There! I'm at the pink ball.", 8)
        self.wait_for(lambda: self.speeds() == (0, 0), SOON)
        self.assertGreater(self.gap(), 0.18)
        self.assertLess(self.gap(), 0.27)
        self.assertLess(abs(self.aside()), 15)
        self.assertGreaterEqual(self.rover.distance.level or 9, robot.AUTO_STOP_AT)
        time.sleep(0.5)
        self.assertEqual(self.speeds(), (0, 0))
        self.assertTrue(self.news()["going"])  # It waits there, still watching.

        self.put("pink", (0.95, -0.05))
        self.wait_for(lambda: self.speeds()[0] > 0 and self.news()["says"] == "Chasing the pink ball.", 5)
        self.wait_for(lambda: self.gap() < 0.4, 8)

    def test_each_colour_is_chased_and_the_others_are_ignored(self):
        for colour, side in (("blue", -1), ("green", 1)):
            with self.subTest(colour):
                self.assertGreater(self.aside(colour) * side, 15)
                self.chase(what=colour)
                self.wait_for(lambda: abs(self.aside(colour)) < 6, 4)  # It turned towards that one.
                self.rover.self_driving.stop()
                self.wait_for(self.rover._wheels_stopped)
                time.sleep(0.3)  # They roll on for a moment.
                self.motors.put(0, 0)  # Back where it began.

    def test_stays_still_while_it_cannot_see_the_ball_and_sets_off_when_it_can(self):
        self.put("pink", None)
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["says"] and not self.news()["problem"])
        self.assertIn("I can't see the pink ball yet", self.news()["says"])
        page.go()
        time.sleep(1.2)
        self.assertEqual(self.commands, [])  # Not even to look about.
        self.assertEqual(self.rover._wanted_look, (0, 0))
        self.assertIn("Looking for the pink ball", self.news()["says"])
        self.put("pink", FAR)
        self.wait_for(lambda: self.speeds()[0] > 0, 1)  # The user asked for that: "once it sees it".

        self.put("pink", None)
        self.wait_for(lambda: self.speeds() == (0, 0), SOON + 0.3)
        self.wait_for(lambda: "Looking for the pink ball" in self.news()["says"])
        told = len(self.commands)
        time.sleep(0.6)
        self.assertEqual({command[1:] for command in self.commands[told:]} - {(0, 0)}, set())
        self.assertTrue(self.news()["going"])
        self.put("pink", FAR)
        self.wait_for(lambda: self.speeds()[0] > 0, 1)

    def test_camera_turns_to_where_the_ball_was_last_seen(self):
        self.put("pink", (0.9, 0.44))
        Page(self)
        self.wait_for(lambda: self.rover._wanted_look[0] > 15, 1)
        self.put("pink", None)
        self.wait_for(lambda: self.speeds() == (0, 0), SOON + 0.3)
        time.sleep(0.3)
        looks = {self.rover._wanted_look for _ in range(20) if time.sleep(0.02) is None}
        self.assertEqual(len(looks), 1)  # It doesn't look about.
        self.assertEqual(looks.pop()[1], 0)

    def test_a_person_can_still_turn_the_camera(self):
        self.put("pink", None)
        page = Page(self, go=False)
        self.wait_for(lambda: not self.news()["problem"])
        page.go()
        self.rover.look(40, 10)
        time.sleep(0.5)
        self.assertEqual(self.rover._wanted_look, (40, 10))
        self.put("pink", (0.8, 0.6))  # Now it is in view, if only from the side.
        self.wait_for(lambda: self.speeds() != (0, 0), 2)
        self.wait_for(lambda: self.speeds()[1] > self.speeds()[0], 1)  # It turns left.

    def test_something_in_the_way_stops_it_until_that_has_gone(self):
        self.chase()
        self.rover.distance = Gauge("distance", lambda: 0.15, 0.05)
        self.wait_for(lambda: self.speeds() == (0, 0), SOON)
        self.wait_for(lambda: "Something is between me and the pink ball" in self.news()["says"])
        self.rover.distance = Gauge("distance", lambda: 1.5, 0.05)
        self.wait_for(lambda: self.speeds()[0] > 0, 1)
        self.assertFalse(self.rover.state()["blocked"])


class StopTest(RoomTest):
    """Any stop ends it, and only a new press of Go starts another."""

    def test_every_way_of_stopping(self):
        rover = self.rover
        go = dict(x=0, y=1, speed=0.2, client="other", seq=5, press=5)
        ways = {
            "the Stop button, on any page": (rover.self_driving.stop, "pressed Stop"),
            "letting go of the pad": (lambda: rover.drive(0, 0, 0.2, "other", 6, 5), "driving controls"),
            "a late stop": (lambda: rover.drive(0, 0, 0.2, "other", 1, 1), "driving controls"),
            "Auto-stop switched off": (lambda: setattr(rover, "auto_stop", False), "Auto-stop was switched off"),
        }
        rover.drive(**go)
        rover.drive(0, 0, 0.2, "other", 6, 5)
        self.wait_for(rover._wheels_stopped)
        for name, (stop, why) in ways.items():
            with self.subTest(name):
                page = self.chase()
                stop()
                self.assert_ends(page, why)
                page.close()
                rover.auto_stop = True
                time.sleep(0.2)
                self.assertEqual(self.speeds(), (0, 0))  # Switching it on again starts nothing.

    def test_a_person_driving_always_wins(self):
        page = self.chase()
        self.rover.drive(0, -1, 0.6, "somebody", 1, 1)
        self.wait_for(lambda: self.speeds()[0] < -0.2, SOON)  # Backwards, at their speed.
        self.assertFalse(self.news()["going"])
        with self.assertRaisesRegex(BusyError, "too late"):
            page.go()
        self.rover.drive(0, 0, 0.6, "somebody", 2, 1)
        self.assert_ends(page, "driving controls")

    def test_a_go_that_is_ignored_still_ends_it(self):
        self.rover.drive(0, 1, 0.2, "somebody", 1, 1)
        time.sleep(DRIVE_TIMEOUT + 0.1)
        page = self.chase()
        self.assertFalse(self.rover.drive(0, 1, 0.2, "somebody", 2, 1))  # That press is over.
        self.assert_ends(page, "driving controls")

    def test_go_is_refused_while_somebody_is_driving(self):
        self.rover.drive(1, 0, 0.2, "somebody", 1, 1)
        page = Page(self, go=False)
        with self.assertRaisesRegex(BusyError, "Somebody is driving"):
            page.go()
        self.assertFalse(self.news()["going"])

    def test_a_person_overtakes_a_go_that_is_still_on_its_way(self):
        def stop():
            self.rover.drive(0, 0, 0.2, "somebody", 9, 9)

        def drive_a_little():
            self.rover.drive(0, 1, 0.2, "somebody", 10, 10)
            time.sleep(DRIVE_TIMEOUT + 0.1)  # Their connection drops, so no stop comes.
            self.wait_for(self.rover._wheels_stopped)

        def late_press():
            self.assertFalse(self.rover.drive(0, 1, 0.2, "somebody", 11, 10))

        for name, press in (("a stop", stop), ("driving", drive_a_little), ("a press that is over", late_press)):
            with self.subTest(name):
                page = Page(self, go=False)
                self.wait_for(lambda: self.news()["outline"])  # Everything is ready for Go.
                press()
                with self.assertRaisesRegex(BusyError, "stopped, or came too late"):
                    page.go()
                self.assert_stays_still(page)

    def test_sleep_ends_it_and_waking_does_not_bring_it_back(self):
        page = self.chase()
        self.rover.sleep()
        self.assertEqual(self.speeds(), (0, 0))
        look = self.rover._wanted_look
        told = len(self.commands)
        for ask in (page.go, lambda: self.rover.self_driving.choose("pink")):
            with self.assertRaisesRegex(AsleepError, "asleep"):
                ask()
        self.assertFalse(self.rover.drive_itself(page.number, 0.2, 0, time.monotonic()))
        self.rover.look_along(page.number, 30)
        time.sleep(0.4)
        self.assertEqual((len(self.commands), self.rover._wanted_look), (told, look))
        self.rover.wake(self.rover._sleeps)
        self.wait_for(lambda: self.rover.state()["sleep"] == "awake" and self.rover.distance.seen)
        self.assert_ends(page, "went to sleep")

    def test_turning_off_ends_it_even_if_that_fails(self):
        self.rover.power_off = mock.Mock(side_effect=BusyError("not allowed"))
        page = self.chase()
        with self.assertRaises(BusyError):
            self.rover.turn_off()
        self.rover.power_off.assert_called_once()
        self.assert_ends(page, "turning off")

    def test_the_program_ending_stops_the_wheels(self):
        page = self.chase()
        self.rover.close()
        self.assertEqual(self.speeds(), (0, 0))
        self.assertFalse(self.news()["going"])
        self.assertFalse(self.rover.drive_itself(page.number, 0.2, 0, time.monotonic()))
        with self.assertRaises(BusyError):
            self.rover.self_driving.choose("pink")

    def test_late_and_repeated_requests_cannot_set_it_off(self):
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["outline"])
        self.rover.self_driving.stop()  # This overtakes Go on the way, and may come from another page.
        with self.assertRaisesRegex(BusyError, "stopped, or came too late"):
            page.go()
        self.assert_stays_still(page)

        page = self.chase()
        page.go()  # The same request twice changes nothing.
        time.sleep(0.2)
        self.assertGreater(self.speeds()[0], 0)
        self.rover.self_driving.stop()
        self.assert_ends(page, "pressed Stop")
        newer = Page(self, go=False)
        self.assertNotEqual(newer.number, page.number)
        self.wait_for(lambda: self.news()["outline"])
        self.assert_stays_still(page)  # The old number doesn't work for the new one.
        self.assertFalse(newer.over)

    def test_a_go_that_was_refused_is_used_up(self):
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["outline"])
        self.rover.auto_stop = False
        with self.assertRaisesRegex(BusyError, "Auto-stop is off"):
            page.go()
        self.rover.auto_stop = True
        self.assert_stays_still(page)

    def test_another_page_cannot_take_over_a_chase(self):
        page = self.chase()
        with self.assertRaisesRegex(BusyError, "Press Stop first"):
            self.rover.self_driving.choose("green")
        self.assertTrue(self.news()["going"])
        page.driving.stop()
        self.rover.self_driving.choose("green")


class LostPageTest(RoomTest):
    def test_stops_when_the_page_goes_quiet_and_stays_stopped_when_it_is_back(self):
        page = self.chase()
        page.close()
        self.assert_ends(page, "closed, or lost its connection", TIMED_OUT + 0.1)  # It tells every 0.1 seconds.
        self.assertFalse(self.rover.self_driving.still_here(page.number))
        self.assert_stays_still(page)

    def test_a_late_message_does_not_save_it(self):
        page = Page(self, go=False)
        page.close()
        time.sleep(0.15)
        with self.rover._lock:
            self.rover.self_driving._now.heard_at -= DRIVE_TIMEOUT + 0.1
        self.assertFalse(self.rover.self_driving.still_here(page.number))
        self.assertIsNone(self.news()["number"])

    def test_another_page_cannot_keep_it_going(self):
        page = self.chase()
        page.close()
        end = time.monotonic() + DRIVE_TIMEOUT + 0.2
        while time.monotonic() < end:
            self.assertFalse(self.rover.self_driving.still_here(page.number - 1))
            time.sleep(0.05)
        self.assert_ends(page, "closed, or lost", SOON)

    def test_a_page_that_only_chose_is_forgotten_too(self):
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["outline"])
        page.close()
        self.wait_for(lambda: self.news()["number"] is None, TIMED_OUT + 0.1)
        self.assertIsNone(self.news()["outline"])
        with self.assertRaises(BusyError):
            page.go()


class BrokenPartTest(RoomTest):
    """A part that gets stuck or fails stops the wheels."""

    def test_pictures_stop_coming(self):
        page = self.chase()
        self.rover.camera.picture = lambda after, timeout=1.0: time.sleep(min(timeout, 0.1))
        self.assert_ends(page, "No new pictures", TIMED_OUT)

    def test_waiting_for_a_picture_never_ends(self):
        never = threading.Event()
        self.addCleanup(never.set)
        page = self.chase()
        self.rover.camera.picture = lambda after, timeout=1.0: never.wait(20) and None
        self.assert_ends(page, "No new pictures", TIMED_OUT)

    def test_pictures_come_late(self):
        page = self.chase()
        newest = self.rover.camera.picture

        def old(after, timeout=1.0):
            number, picture, came = newest(after)
            return number, picture, came - 2

        self.rover.camera.picture = old
        self.assert_ends(page, "No new pictures", TIMED_OUT)

    def test_the_camera_fails(self):
        page = self.chase()
        self.rover.camera.problem = "unplugged"
        self.assert_ends(page, "camera isn't working")

    def test_the_ball_finder_fails(self):
        page = self.chase()
        with self.assertLogs("selfdrive", "ERROR"), \
                mock.patch.object(simulator.PretendBallFinder, "find", side_effect=RuntimeError("bad picture")):
            self.assert_ends(page, r"Looking went wrong \(bad picture\)")

    def test_the_ball_finder_hangs(self):
        page, never = self.chase(), threading.Event()
        self.addCleanup(never.set)
        with mock.patch.object(simulator.PretendBallFinder, "find", side_effect=lambda *_: never.wait(20) and []):
            self.assert_ends(page, "took too long", TIMED_OUT)
            # Nor can a new one start while it hangs.
            newer = Page(self, go=False)
            time.sleep(0.3)
            with self.assertRaisesRegex(BusyError, "camera isn't ready"):
                newer.go()

    def test_a_slow_look_is_too_old_to_drive_by(self):
        page = self.chase()

        def slow(finder, picture, colour):
            time.sleep(DRIVE_TIMEOUT + 0.4)
            return [box for seen, box in picture if seen == colour]

        with mock.patch.object(simulator.PretendBallFinder, "find", slow):
            self.assert_ends(page, "took too long", TIMED_OUT, stays=1.5)

    def test_a_command_never_stands_even_if_nothing_else_notices(self):
        """Without any of the other checks, the wheels still stop when the commands do."""
        page, never = self.chase(), threading.Event()
        self.addCleanup(never.set)
        with mock.patch.object(SelfDriving, "check", lambda self: None), \
                mock.patch.object(simulator.PretendBallFinder, "find", side_effect=lambda *_: never.wait(20) and []):
            self.wait_for(lambda: self.speeds() == (0, 0), TIMED_OUT)
            self.assertTrue(self.rover.self_driving.is_going(page.number))
            time.sleep(0.5)
            self.assertEqual(self.speeds(), (0, 0))

    def test_a_check_that_fails_stops_it(self):
        page = self.chase()
        with self.assertLogs("selfdrive", "ERROR"), \
                mock.patch.object(SelfDriving, "_trouble", side_effect=RuntimeError("a mistake in the program")):
            self.wait_for(lambda: self.speeds() == (0, 0), SOON)
        self.assert_ends(page, "couldn't check that it is safe")

    def test_the_distance_sensor_fails_goes_missing_or_hangs(self):
        never = threading.Event()
        self.addCleanup(never.set)

        def fails():
            raise OSError("loose cable")

        for name, change, within in (
                ("fails", lambda: setattr(self.rover, "distance", Gauge("distance", fails, 0.05)), SOON),
                ("is missing", lambda: setattr(self.rover, "distance", None), SOON),
                ("hangs", lambda: setattr(self.rover.distance, "_read", lambda: never.wait(20) and None), TIMED_OUT)):
            with self.subTest(name):
                self.rover.distance = Gauge("distance", lambda: 1.5, 0.05)
                self.wait_for(lambda: self.rover.distance.seen)
                page = self.chase()
                if name == "fails":
                    with self.assertLogs("rover", "ERROR"):
                        change()
                        self.wait_for(lambda: not self.news()["going"])
                else:
                    change()
                self.assert_ends(page, "distance sensor isn't working", within, stays=0.3)
                page.close()

    def test_the_wheels_fail(self):
        page = self.chase()
        real = self.motors.robot_move

        def broken(forward, turn):
            if forward or turn:  # Stopping still works, or nothing could stop it.
                raise OSError("loose cable")
            real(forward, turn)

        with self.assertLogs("rover", "ERROR"), mock.patch.object(self.motors, "robot_move", broken):
            self.put("pink", (1.5, -0.1))  # So that it steers, which needs a new command.
            self.wait_for(lambda: not self.news()["going"])
        self.assert_ends(page, "wheels had a problem")
        # Somebody has to see the wheels work first.
        newer = Page(self, go=False)
        self.wait_for(lambda: self.news()["outline"])
        with self.assertRaisesRegex(BusyError, "The wheels aren't working"):
            newer.go()

    def test_the_wheel_counters_fail(self):
        page = self.chase()
        with self.assertLogs("rover", "ERROR"), \
                mock.patch.object(simulator.Motor, "distance", mock.PropertyMock(side_effect=OSError("loose cable"))):
            self.assert_ends(page, "wheels aren't working")

    def test_a_wheel_that_is_not_keeping_up(self):
        page = self.chase()
        with mock.patch.object(WheelCheck, "fault", "left"):
            self.assert_ends(page, "left wheel isn't keeping up")

    def test_pushing_against_something_the_sensor_cannot_see(self):
        page = self.chase()
        with mock.patch.object(simulator.Motor, "exact", 0.0):  # The wheels are asked to turn, but don't.
            self.assert_ends(page, "wheels are stuck", 4.5)

    def test_the_camera_mount_fails(self):
        self.put("pink", (0.9, 0.42))
        with self.assertLogs("rover", "ERROR"), \
                mock.patch.object(self.rover, "_point", side_effect=OSError("loose cable")):
            page = Page(self)
            self.assert_ends(page, "camera can't turn", 1.5)


class GoTest(RoomTest):
    """Go is refused, with the reason, unless everything works."""

    def refused(self, why):
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["says"], message="it isn't looking")
        self.assertRegex(self.news()["problem"], why)  # The page can say so before anybody presses Go.
        with self.assertRaisesRegex(BusyError, why):
            page.go()
        page.close()
        time.sleep(0.2)
        self.assertEqual(self.commands, [])

    def test_auto_stop_must_be_on(self):
        self.rover.auto_stop = False
        self.refused("Auto-stop is off. It must be on")

    def test_the_distance_sensor_must_work(self):
        self.rover.distance = None
        self.refused("distance sensor isn't working")
        with self.assertLogs("rover", "ERROR"):
            self.rover.distance = Gauge("distance", mock.Mock(side_effect=OSError("loose cable")), 0.05)
            self.wait_for(lambda: self.rover.distance.problem)
        self.refused("distance sensor isn't working")

    def test_the_camera_and_the_wheels_must_work(self):
        self.rover.camera.problem = "unplugged"
        self.refused("camera isn't working")
        self.rover.camera.problem = None
        with mock.patch.object(WheelCheck, "fault", "right"):
            self.refused("right wheel isn't keeping up")

    def test_the_first_picture_must_have_come(self):
        with mock.patch.object(self.rover.camera, "picture", lambda after, timeout=1.0: None):
            page = Page(self, go=False)
            time.sleep(0.3)
            with self.assertRaisesRegex(BusyError, "camera isn't ready yet"):
                page.go()

    def test_a_sensor_that_has_seen_nothing_yet_gives_a_warning(self):
        self.rover.distance = Gauge("distance", lambda: None, 0.05)
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["outline"])
        self.assertIsNone(self.news()["problem"])
        self.assertIn("Auto-stop can't see anything yet", self.news()["warning"])
        page.go()  # It is only a warning.
        self.wait_for(lambda: self.speeds()[0] > 0)

    def test_must_be_awake_and_ready(self):
        self.rover.sleep()
        with self.assertRaises(AsleepError):
            self.rover.self_driving.choose("pink")
        starting = threading.Event()
        self.addCleanup(starting.set)
        self.rover.distance._start = starting.wait
        self.rover.wake(self.rover._sleeps)
        page = Page(self, go=False)
        with self.assertRaisesRegex(BusyError, "isn't ready yet"):
            page.go()
        self.assertEqual(self.speeds(), (0, 0))


class Job:
    """A made-up feature that asks for whatever it is told to."""

    wants = (0.0, 0.0, None)

    def look(self, picture, look, guide, lens):
        return None

    def steer(self, heading, sensor, stop_at, now):
        return self.wants

    def says(self, going):
        return "Testing."


class LimitsTest(RoomTest):
    def setUp(self):
        super().setUp()
        self.rover.self_driving = SelfDriving(self.rover, lambda what: Job())

    def go(self):
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["says"] and not self.news()["problem"])
        page.go()
        return page

    def test_never_faster_than_slow_and_never_backwards(self):
        most, spin = SLOW * self.motors.max_motor_speed, SLOW * TURN_SCALE * self.motors.max_robot_angular_speed
        self.addCleanup(setattr, Job, "wants", Job.wants)
        self.go()
        for wants, forward, turn in (((1.0, 0.0, None), most, 0), ((-1.0, 0.0, None), 0, 0), ((0.0, 1.0, None), 0, spin),
                                     ((0.0, -1.0, None), 0, -spin), ((9.0, 9.0, None), most, spin)):
            with self.subTest(wants=wants):
                Job.wants = wants
                time.sleep(0.4)
                self.assertAlmostEqual(self.commands[-1][1] if self.commands else 0, forward)
                self.assertAlmostEqual(self.commands[-1][2] if self.commands else 0, turn)

    def test_auto_stop_holds_whatever_it_asks_for(self):
        self.addCleanup(setattr, Job, "wants", Job.wants)
        Job.wants = (1.0, 0.0, None)
        self.rover.distance = Gauge("distance", lambda: robot.AUTO_STOP_AT + 0.03, 0.05)
        self.wait_for(lambda: self.rover.distance.seen)
        page = self.go()
        time.sleep(0.6)
        self.assertEqual({command[1:] for command in self.commands}, set())
        self.assertTrue(self.rover.state()["blocked"])
        page.driving.stop()

    def test_only_the_motor_thread_moves_the_wheels(self):
        self.addCleanup(setattr, Job, "wants", Job.wants)
        Job.wants = (0.2, 0.05, None)
        self.go()
        self.wait_for(lambda: self.speeds()[0] > 0)
        self.rover.self_driving.stop()
        self.wait_for(lambda: self.speeds() == (0, 0))
        self.assertEqual(self.commanders, {self.rover._thread})


class SleepyTest(RoomTest):
    """A page that says it is still here isn't somebody using the robot."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pin = Pin(Path(folder.name) / "pin.json")
        self.server = make_server(self.rover, self.pin, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, data, cookie=None, **headers):
        """Send this to /self-drive/, or to all of `path` if it begins with a slash."""
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            connection.request("POST", path if path[0] == "/" else "/self-drive/" + path, json.dumps(data),
                               {"Cookie": "rover=" + (self.pin.cookie if cookie is None else cookie), **headers})
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            connection.close()

    def test_all_of_it_over_the_web(self):
        status, answer = self.post("choose", {"what": "pink"})
        self.assertEqual(status, 200)
        number = answer["number"]
        self.assertEqual(self.post("still-here", {"number": number}), (200, {"over": False}))
        self.wait_for(lambda: self.post("still-here", {"number": number}) and self.news()["outline"])
        self.assertEqual(self.post("go", {"number": number}), (200, {"ok": True}))
        self.wait_for(lambda: self.post("still-here", {"number": number}) and self.speeds()[0] > 0)
        self.assertEqual(self.post("/faces/follow", {"on": True}), (503, {"error": "The robot is driving itself. Press Stop first."}))
        self.assertEqual(self.post("/faces/follow", {"on": False})[0], 200)
        self.assertEqual(self.post("stop", {}), (200, {"ok": True}))
        self.wait_for(lambda: self.speeds() == (0, 0), SOON)
        self.assertEqual(self.post("still-here", {"number": number}), (200, {"over": True}))
        status, answer = self.post("go", {"number": number})
        self.assertEqual((status, answer["error"]), (503, "That was stopped, or came too late. Press Go again."))

    def test_needs_the_pin_and_the_right_address(self):
        number = self.rover.self_driving.choose("pink")
        self.wait_for(lambda: self.rover.self_driving.still_here(number) and self.news()["outline"])
        for path, data in (("choose", {"what": "pink"}), ("still-here", {"number": number}), ("go", {"number": number}),
                           ("stop", {})):
            with self.subTest(path):
                self.assertEqual(self.post(path, data, cookie="wrong")[0], 401)
                self.assertEqual(self.post(path, data, Host="example.com")[0], 403)
                self.assertEqual(self.post(path, data, Origin="http://example.com")[0], 403)
                self.assertTrue(self.rover.self_driving.still_here(number))
        self.assertFalse(self.news()["going"])

    def test_bad_requests_change_nothing(self):
        number = self.rover.self_driving.choose("pink")
        for path, data, status in (("choose", {"what": "purple"}, 400), ("choose", {}, 400), ("choose", {"what": 3}, 400),
                                   ("go", {}, 400), ("go", {"number": "1"}, 400), ("still-here", {"number": True}, 400),
                                   ("dance", {}, 404)):
            with self.subTest(path, data=data):
                self.assertEqual(self.post(path, data)[0], status)
        self.assertTrue(self.rover.self_driving.still_here(number))
        self.rover.self_driving = None
        self.assertEqual(self.post("choose", {"what": "pink"}), (503, {"error": "Self-driving couldn't start."}))

    def test_falls_asleep_while_it_waits_for_a_ball(self):
        self.put("pink", None)
        self.set(robot, SLEEP_AFTER=1.5, SLEEP_WARNING=0.5)
        self.rover.touched()
        number = self.post("choose", {"what": "pink"})[1]["number"]
        self.wait_for(lambda: self.post("still-here", {"number": number}) and not self.news()["problem"])
        self.assertEqual(self.post("go", {"number": number})[0], 200)  # Pressing Go does count.
        pressed = time.monotonic()
        while self.rover.state()["sleep"] == "awake":
            self.assertLess(time.monotonic() - pressed, 3, "it never fell asleep")
            self.post("still-here", {"number": number})
            time.sleep(0.05)
        self.assertGreater(time.monotonic() - pressed, 1.4)
        self.assertEqual(self.news()["ended"]["why"], "The robot went to sleep")
        self.assertEqual(self.post("choose", {"what": "pink"})[0], 503)
        self.assertEqual(self.commands, [])

    def test_choosing_again_and_again_does_not_keep_it_awake(self):
        self.set(robot, SLEEP_AFTER=1.0, SLEEP_WARNING=0.3)  # The page chooses again by itself after a hiccup.
        self.rover.touched()
        end = time.monotonic() + 2.5
        while self.rover.state()["sleep"] == "awake":
            self.assertLess(time.monotonic(), end, "it never fell asleep")
            self.post("choose", {"what": "pink"})
            time.sleep(0.05)

    def test_stays_awake_while_it_is_driving(self):
        self.set(robot, SLEEP_AFTER=0.8, SLEEP_WARNING=0.3)
        self.chase()
        time.sleep(1.5)
        self.assertEqual(self.rover.state()["sleep"], "awake")
        self.assertGreater(self.speeds()[0], 0)


class OtherPartsTest(RoomTest):
    def test_go_switches_follow_face_off_and_it_stays_off(self):
        self.rover.greeter.save("", "Ada", "Hi", b"photo")
        self.rover.greeter.follow(True)
        page = Page(self, go=False)
        self.wait_for(lambda: self.news()["says"] and not self.news()["problem"])
        self.assertTrue(self.rover.greeter.following)  # Choosing a ball changes nothing yet.
        page.go()
        self.assertFalse(self.rover.greeter.following)
        with self.assertRaisesRegex(BusyError, "Press Stop first"):
            self.rover.refuse_while_driving_itself()  # What switching it on again asks first.
        self.assertFalse(self.rover.can_follow())
        look = self.rover._wanted_look
        self.rover.turn_towards(50, 20)
        self.assertEqual(self.rover._wanted_look, look)
        page.driving.stop()
        self.rover.refuse_while_driving_itself()
        self.assertTrue(self.rover.can_follow())

    def test_follow_face_never_drives(self):
        self.rover.greeter.save("", "Ada", "Hi", b"photo")
        self.rover.camera.person.place = lambda: (1.2, 0.5)
        self.rover.greeter.follow(True)
        self.wait_for(lambda: self.rover._wanted_look[0] > 10)
        self.assertEqual(self.commands, [])
        self.assertFalse(self.rover.drive_itself(None, 0.2, 0, time.monotonic()))

    def test_only_looks_while_a_ball_is_chosen(self):
        asked = []
        newest = self.rover.camera.picture
        self.rover.camera.picture = lambda after, timeout=1.0: asked.append(time.monotonic()) or newest(after)
        time.sleep(0.4)
        self.assertEqual(asked, [])
        page = Page(self, go=False)
        time.sleep(1)
        self.assertTrue(5 < len(asked) < 14, len(asked))  # About ten a second.
        page.driving.stop()
        time.sleep(0.15)
        asked.clear()
        time.sleep(0.4)
        self.assertEqual(asked, [])

    def test_a_slow_look_holds_nothing_else_up(self):
        self.put("pink", None)
        Page(self, go=False)
        with mock.patch.object(simulator.PretendBallFinder, "find", side_effect=lambda *_: time.sleep(0.4) or []):
            time.sleep(0.2)
            waits = []
            for _ in range(40):
                began = time.monotonic()
                self.rover.state()
                waits.append(time.monotonic() - began)
                time.sleep(0.01)
            self.assertLess(max(waits), 0.1)
            began = time.monotonic()
            self.rover.drive(0, 1, 0.2, "somebody", 1, 1)
            self.wait_for(lambda: self.speeds()[0] > 0, 0.3)
            self.assertLess(time.monotonic() - began, 0.3)


class CameraTest(unittest.TestCase):
    """The real camera's pictures, as self-driving gets them."""

    def test_each_picture_comes_once_with_its_time(self):
        stores = []
        feed = CameraFeed(lambda store: stores.append(store) or (lambda: None))
        self.addCleanup(feed.rest)
        self.assertIsNone(feed.picture(0, 0.05))  # This wakes it up.
        end = time.monotonic() + 2
        while not stores and time.monotonic() < end:
            time.sleep(0.01)
        image = FakeImage()
        stores[0](image)
        came = time.monotonic()
        number, picture, at = feed.picture(0, 1)
        self.assertEqual((number, picture), (1, image))
        self.assertAlmostEqual(at, came, delta=0.05)
        self.assertIsNone(feed.picture(number, 0.05))  # The same one never looks like news.
        self.assertEqual(feed.frame(0), (1, b"picture"))
        feed.rest()
        self.assertIsNone(feed.picture(0, 0.05))
        self.assertFalse(feed.waking)


class WithoutItTest(unittest.TestCase):
    def test_a_rover_without_self_driving_works_as_before(self):
        rover = Rover(drive=simulator.Drive())
        rover.start()
        self.addCleanup(rover.close)
        self.assertIsNone(rover.state()["self_driving"])
        self.assertTrue(rover.drive(0, 1, 0.2))
        rover.auto_stop = False
        self.assertFalse(rover.drive_itself(1, 0.2, 0, time.monotonic()))
        self.assertTrue(rover.drive(0, 0, 0.2))
        self.assertEqual(rover._wanted_drive, STOPPED)


if __name__ == "__main__":
    unittest.main()
