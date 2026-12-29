"""Tests for following a face with the camera. No robot, camera or face models needed."""

import math
import tempfile
import threading
import time
import unittest
from collections import deque
from unittest import mock

from rover import simulator
from rover.faces import CENTRE_TIME, GONE_AFTER, OUTLINE_FOLLOWED, RECOGNISE_EVERY, FaceEngine, Greeter
from rover.robot import FOLLOW_NEAR, LENS, LENS_SIZE, PAN_LIMIT, SERVO_SCALE, SERVO_SPEED, SWINGS_KEPT, TILT_LIMIT, Rover
from tests.test_rover import RecordingDrive

ADA, BO, STRANGER = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]
LATE = 0.2  # Seconds that a picture is behind.


class Room:
    """A robot whose camera sees made-up people at set directions, a little late.

    people is a list of (face print, degrees left, degrees up, width in the picture).
    It is also the pretend face engine: a "picture" is the list of faces in it.
    """

    def __init__(self, test, *people, drive=None):
        self.people = list(people)
        self.used = []  # Which ways of looking were used, and when.
        self.broken = None
        self.ready = threading.Event()  # Cleared: looks don't finish.
        self.ready.set()
        test.addCleanup(self.ready.set)
        self.said = []
        self.drive = drive or RecordingDrive()
        self.mount = simulator.PanTilt()
        self.rover = Rover(drive=self.drive, pan_tilt=self.mount)
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.greeter = Greeter(self.picture, self.said.append, lambda: self, folder.name, every=0.5, mount=self.rover)
        self.rover.greeter = self.greeter
        self.ada = self.greeter.save("", "Ada", "Hi Ada", b"a")
        self.greeter.save("", "Bo", "Hi Bo", b"b")
        self.pointed = deque([(0.0, 0.0, 0.0)], maxlen=1000)  # When, and which way.
        self.path = []  # Every place the camera was asked to look.
        self.open = True
        self.rover.start()
        threading.Thread(target=self._record, daemon=True).start()
        test.addCleanup(self.rover.close)
        test.addCleanup(self.greeter.follow, False)
        test.addCleanup(self.greeter.watch, False)
        test.addCleanup(setattr, self, "open", False)

    def _record(self):
        while self.open:
            self.pointed.append((time.monotonic(), *self.camera()))
            wanted = self.wanted()
            if not self.path or self.path[-1] != wanted:
                self.path.append(wanted)
            time.sleep(0.005)

    def camera(self):
        """Which way the camera really points now, in degrees left and up."""
        return self.mount.pan_servo.angle * SERVO_SCALE, -self.mount.tilt_servo.angle * SERVO_SCALE

    def wanted(self):
        return self.rover._wanted_look

    def picture(self):
        if self.broken:
            raise OSError(self.broken)
        now = time.monotonic()
        _, pan, tilt = next((p for p in reversed(list(self.pointed)) if p[0] <= now - LATE), self.pointed[0])
        fx, fy, middle_x, middle_y = LENS[:4]
        faces = []
        for who, left, up, width in self.people:
            if abs(left - pan) > 34 or abs(up - tilt) > 26:
                continue  # Outside the picture.
            x = (middle_x + fx * math.tan(math.radians(pan - left))) / LENS_SIZE[0]
            y = (middle_y + fy * math.tan(math.radians(tilt - up))) / LENS_SIZE[1]
            faces.append((who, (x - width / 2, y - width / 2, width, width)))
        return sorted(faces, key=lambda face: -face[1][2])

    def learn(self, photo):
        return {b"a": ADA, b"b": BO}[photo], photo

    def look_where(self, picture):
        self.used.append("look_where")
        self.ready.wait(10)
        return picture

    def find(self, picture):
        self.used.append("find")
        self.ready.wait(10)
        return [box for _, box in picture]


class RoomTest(unittest.TestCase):
    def wait_for(self, check, seconds=6.0, message="took too long"):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, message)
            time.sleep(0.01)

    def assert_looks_at(self, room, pan, tilt=0, seconds=6.0):
        self.wait_for(lambda: math.dist(room.wanted(), (pan, tilt)) < FOLLOW_NEAR * 1.5, seconds,
                      "the camera didn't turn to {}, {}".format(pan, tilt))

    def following(self, *people, **options):
        room = Room(self, *people, **options)
        room.greeter.follow(True)
        return room


class FollowTest(RoomTest):
    def test_turns_the_right_way_and_settles(self):
        rooms = {(pan, tilt): self.following((ADA, pan, tilt, 0.2))
                 for pan, tilt in ((25, 0), (-25, 0), (0, 18), (0, -18), (-20, 15))}
        for place, room in rooms.items():
            self.assert_looks_at(room, *place)
        time.sleep(0.8)
        settled = {place: room.wanted() for place, room in rooms.items()}
        time.sleep(0.8)
        for place, room in rooms.items():
            with self.subTest(place=place):
                self.assertEqual(room.wanted(), settled[place])  # It doesn't keep fidgeting.
                for axis, there in enumerate(place):
                    self.assertLess(abs(settled[place][axis] - there), FOLLOW_NEAR + 0.5)
                    # It goes straight there: never the wrong way, nor swinging back and forth.
                    steps = [look[axis] * (1 if there >= 0 else -1) for look in room.path]
                    self.assertEqual(steps, sorted(steps))
                    self.assertLess(steps[-1], abs(there) + 1)

    def test_strangers_are_not_followed(self):
        room = self.following((STRANGER, 20, 10, 0.4))
        time.sleep(2.5)
        self.assertEqual(room.path, [(0, 0)])
        room.people.append((ADA, -20, 0, 0.1))  # Smaller, but known.
        self.assert_looks_at(room, -20)

    def test_a_stranger_taking_their_place_is_not_followed(self):
        room = self.following((ADA, 20, 0, 0.2))
        self.assert_looks_at(room, 20)
        room.people = [(STRANGER, 20, 0, 0.2)]
        self.wait_for(lambda: room.wanted() == (0, 0), RECOGNISE_EVERY + GONE_AFTER + 1)

    def test_a_short_gap_is_ignored_but_a_longer_one_centres_once(self):
        room = self.following((ADA, 25, 12, 0.2))
        self.assert_looks_at(room, 25, 12)
        time.sleep(0.6)
        # Now and then it checks that this is still the same person. If that came at the end of the short
        # gap, being sure again would take nearly as long as GONE_AFTER, so begin just after such a check.
        checks = room.used.count("look_where")
        self.wait_for(lambda: room.used.count("look_where") > checks)
        time.sleep(0.3)
        there, people = room.wanted(), room.people
        room.people = []
        time.sleep(GONE_AFTER * 0.6)
        self.assertEqual(room.wanted(), there)
        room.people = people
        time.sleep(1)
        self.assertEqual(room.wanted(), there)
        room.people = []
        left = time.monotonic()
        self.wait_for(lambda: room.wanted() != there)
        self.assertGreater(time.monotonic() - left, GONE_AFTER - 0.4)
        self.assertEqual(room.wanted(), (0, 0))
        time.sleep(CENTRE_TIME)
        self.assertEqual(room.path[-2:], [there, (0, 0)])
        room.people = [(BO, -20, 0, 0.2)]  # It looks again from there, for anyone it knows.
        self.assert_looks_at(room, -20)

    def test_a_short_turn_of_the_head_is_ignored(self):
        room = self.following((ADA, 20, 0, 0.2))
        self.assert_looks_at(room, 20)
        self.wait_for(lambda: room.greeter._sure)
        room.people = [(STRANGER, 20, 0, 0.2)]  # A face is there, but can't be recognised...
        self.wait_for(lambda: not room.greeter._sure)
        time.sleep(0.6)
        room.people = [(ADA, 20, 0, 0.2)]  # ...for a moment.
        time.sleep(1.5)
        self.assertNotIn((0, 0), room.path[1:])
        self.assertTrue(room.greeter._sure)

    def test_stays_with_the_first_of_two_people(self):
        room = self.following((ADA, 15, 0, 0.3), (BO, -15, 0, 0.2))
        self.assert_looks_at(room, 15)
        room.people = [(ADA, 15, 0, 0.1), (BO, -8, 0, 0.5)]  # Bo comes closer.
        time.sleep(RECOGNISE_EVERY + 1)
        self.assertGreater(room.wanted()[0], 10)
        room.people = [(ADA, -10, 0, 0.1), (BO, 15, 0, 0.5)]  # Bo takes Ada's place.
        self.assert_looks_at(room, -10)
        room.people = [(ADA, 15, 0, 0.1), (BO, -8, 0, 0.5)]
        self.assert_looks_at(room, 15)
        room.greeter.watch(True)  # Greeting someone else doesn't change who is followed.
        self.wait_for(lambda: "Hi Bo" in room.said)
        time.sleep(0.5)
        self.assertGreater(room.wanted()[0], 10)
        room.people = room.people[1:]
        self.assert_looks_at(room, -8, seconds=GONE_AFTER + CENTRE_TIME + 4)

    def test_keeps_up_with_someone_walking(self):
        room = self.following((ADA, 0, 0, 0.2))
        started = time.monotonic()
        while time.monotonic() - started < 4:
            pan = min(45, 15 * (time.monotonic() - started))
            room.people = [(ADA, pan, 0, 0.2)]
            self.assertLess(abs(room.camera()[0] - pan), 30)
            time.sleep(0.02)
        self.assert_looks_at(room, 45)

    @mock.patch("rover.robot.HANDS_OFF", 1.5)
    def test_a_person_turning_the_camera_wins(self):
        room = self.following((ADA, 25, 0, 0.2))
        self.assert_looks_at(room, 25)
        room.rover.look(10, 5)  # They can still see Ada from here...
        end = time.monotonic() + 1.3
        while time.monotonic() < end:
            self.assertEqual(room.wanted(), (10, 5))
            time.sleep(0.01)
        self.assert_looks_at(room, 25)  # ...so it follows her again after the pause.
        room.rover.look(-60, 0)  # Now they can't, and it stays where they left it.
        time.sleep(1.5 + GONE_AFTER + 0.8)
        self.assertEqual(room.wanted(), (-60, 0))
        room.greeter.follow(False)
        self.assertEqual(room.wanted(), (-60, 0))

    def test_switching_off_centres_the_camera(self):
        room = Room(self, (ADA, 25, 0, 0.2))
        time.sleep(0.6)
        self.assertEqual((room.path, room.used), ([(0, 0)], []))  # Off until switched on.
        room.greeter.follow(True)
        self.assert_looks_at(room, 25)
        room.greeter.follow(False)
        self.assertEqual(room.wanted(), (0, 0))
        time.sleep(0.4)
        used = len(room.used)
        time.sleep(0.8)
        self.assertEqual(room.wanted(), (0, 0))
        self.assertEqual(len(room.used), used)  # Switched off, it does no work at all.

    def test_stays_within_the_limits(self):
        room = Room(self, (ADA, 0, 0, 0.2))
        for side in (1, -1):
            for _ in range(60):
                room.rover.turn_towards(side * 120, side * 90)
            self.assertEqual(room.wanted(), (side * PAN_LIMIT, side * TILT_LIMIT))

    def test_nods_once_afterwards_and_never_while_following(self):
        room = Room(self, (ADA, 0, 20, 0.2))
        time.sleep(1)  # It nods when it starts.
        asked = []
        servo = type(room.mount.tilt_servo)
        real = servo.target_angle

        def ask(which, angle):
            if which is room.mount.tilt_servo:
                asked.append(round(-angle * SERVO_SCALE, 1))
            real.fset(which, angle)

        with mock.patch.object(servo, "target_angle", real.setter(ask)):
            room.greeter.follow(True)
            self.assert_looks_at(room, 0, 20)
            asked.clear()
            for tilt in (12, 4, -4, -12):  # Down in several goes, stopping each time.
                room.people = [(ADA, 0, tilt, 0.2)]
                time.sleep(1.1)
            self.assertGreater(len(asked), 5)
            self.assertEqual(asked, sorted(asked, reverse=True))
            self.assertLess(asked[-1], -5)
            asked.clear()
            room.greeter.follow(False)
            time.sleep(1.2)
            self.assertEqual(asked, [0, -10, 0])

    def test_never_drives_and_a_stop_is_still_quick(self):
        room = self.following((ADA, 25, 10, 0.2))
        self.assert_looks_at(room, 25, 10)
        self.assertNotIn("move", room.drive.calls)
        room.rover.drive(0, 1, 0.5, "tablet", 1, 1)
        self.wait_for(lambda: "move" in room.drive.calls)
        room.people = [(ADA, 0, -10, 0.2)]  # Keep the camera busy.
        time.sleep(0.3)
        room.drive.calls.clear()
        room.rover.drive(0, 0, 0, "tablet", 2, 1)
        self.wait_for(lambda: "stopped" in room.drive.calls, 0.15, "the wheels were slow to stop")
        self.assert_looks_at(room, 0, -10)
        self.assertNotIn("move", room.drive.calls)

    def test_greeting_is_the_same_with_following_and_shares_each_look(self):
        for follow in (False, True):
            with self.subTest(follow=follow):
                room = Room(self, (ADA, 0, 0, 0.2))
                room.greeter._again_after = 1.0
                room.greeter.follow(follow)
                room.greeter.watch(True)
                time.sleep(3)
                self.assertEqual(room.said, ["Hi Ada"])
                # Once every 0.5 s or so, for greeting and following together.
                looks = room.used.count("look_where")
                self.assertTrue(4 <= looks <= 7, room.used)
                self.assertEqual("find" in room.used, follow)
                people, room.people = room.people, []
                time.sleep(1.6)
                room.people = people
                time.sleep(0.8)
                self.assertEqual(room.said, ["Hi Ada", "Hi Ada"])
                room.greeter.watch(False)
                room.greeter._last_seen.clear()
                time.sleep(0.8)
                self.assertEqual(len(room.said), 2)  # Following alone greets nobody.
                self.assertEqual(room.greeter.following, follow)

    def test_recognises_only_now_and_then(self):
        room = self.following((ADA, 0, 0, 0.2))
        time.sleep(4)
        self.assertGreater(room.used.count("find"), 8)
        self.assertLessEqual(room.used.count("look_where"), 4)

    def test_faults_are_shown_and_it_recovers(self):
        room = self.following((ADA, 25, 0, 0.2))
        self.assert_looks_at(room, 25)
        self.assertTrue(room.rover.state()["following"])
        self.assertNotIn("follow", room.rover.state()["problems"])
        with self.assertLogs("faces", "ERROR"):
            room.broken = "no camera"
            self.wait_for(lambda: room.wanted() == (0, 0))
            self.assertEqual(room.rover.state()["problems"]["follow"], "no camera")
        room.broken = None
        self.assert_looks_at(room, 25)
        self.assertNotIn("follow", room.rover.state()["problems"])

        with self.assertLogs("rover", "ERROR"):
            with mock.patch.object(room.rover, "_point", side_effect=OSError("loose cable")):
                room.people = [(ADA, 0, 0, 0.2)]
                self.wait_for(lambda: "follow" in room.rover.state()["problems"])
                self.assertIn("loose cable", room.rover.state()["problems"]["follow"])
                stuck = room.wanted()
                time.sleep(0.8)
                self.assertIn(room.wanted(), (stuck, (0, 0)))  # It doesn't run on without the mount.
        self.wait_for(lambda: "pan_tilt" not in room.rover.state()["problems"])
        self.assert_looks_at(room, 0)
        self.assertNotIn("follow", room.rover.state()["problems"])

    def test_says_so_when_it_knows_nobody(self):
        room = Room(self, (ADA, 25, 0, 0.2))
        for person in room.greeter.people():
            room.greeter.remove(person["id"])
        self.assertNotIn("follow", room.rover.state()["problems"])
        room.greeter.follow(True)
        time.sleep(0.5)
        self.assertIn("doesn't know anyone", room.rover.state()["problems"]["follow"])
        self.assertEqual(room.used, [])  # The camera isn't needed for this.
        room.greeter.save("", "Ada", "", b"a")
        self.assert_looks_at(room, 25)
        self.assertNotIn("follow", room.rover.state()["problems"])

    def test_no_mount(self):
        rover = Rover(problems={"pan_tilt": "unplugged"})
        picture = mock.Mock()
        with tempfile.TemporaryDirectory() as folder:
            rover.greeter = Greeter(picture, None, simulator.PretendFaces, folder, mount=rover)
            rover.greeter._people = {"x": {"name": "Ada", "greeting": "", "prints": [ADA]}}
            rover.greeter.follow(True)
            self.addCleanup(rover.greeter.follow, False)
            time.sleep(0.4)
            self.assertIn("unplugged", rover.state()["problems"]["follow"])
            picture.assert_not_called()

    def test_eyes_stay_on_while_following(self):
        room = self.following()
        self.assertIsNotNone(room.rover.expression())
        room.greeter.follow(False)
        self.assertIsNone(room.rover.expression())

    def test_faces_are_placed_as_parts_of_the_picture(self):
        engine = FaceEngine.__new__(FaceEngine)  # Without the models.
        engine._find = lambda image, longest: (mock.Mock(width=320, height=240), "pixels", [[32, 24, 64, 48, 0]])
        engine._print = lambda pixels, face: ADA
        self.assertEqual(engine.find("photo"), [(0.1, 0.1, 0.2, 0.2)])
        self.assertEqual(engine.look_where("photo"), [(ADA, (0.1, 0.1, 0.2, 0.2))])
        # A crowd: every face has a place, but only the biggest four are compared with people it knows.
        engine._find = lambda image, longest: (mock.Mock(width=320, height=240), "pixels", [[32, 24, 64, 48, 0]] * 6)
        self.assertEqual([face for face, _ in engine.look_where("photo")], [ADA] * 4 + [None] * 2)


class OutlineTest(RoomTest):
    """What /state says about where the faces are."""

    def marks(self, room):
        """For each face with an outline, whether it is marked as the one being followed. None without any."""
        faces = room.rover.state()["faces"]
        return [box[4] for box in faces["boxes"]] if faces else None

    def test_who_is_there_shows_everyone_for_a_couple_of_seconds(self):
        room = Room(self, (ADA, 10, 5, 0.2), (STRANGER, -10, 0, 0.1))
        time.sleep(0.3)
        self.assertIsNone(room.rover.state()["faces"])
        self.assertEqual(room.used, [])  # Nothing looks by itself.
        room.greeter.test()
        faces = room.rover.state()["faces"]
        self.assertEqual(faces["look"], [0, 0])
        self.assertEqual([box[4] for box in faces["boxes"]], [False, False])
        for box, (_, *there, width) in zip(faces["boxes"], room.people):
            self.assertEqual(box[2:4], [width, width])
            place = room.rover.direction(box[0] + width / 2, box[1] + width / 2)
            self.assertLess(math.dist(place, there), 0.1)
        time.sleep(1.5)
        self.assertIsNotNone(room.rover.state()["faces"])
        self.wait_for(lambda: room.rover.state()["faces"] is None, 0.8)
        self.assertEqual(room.used, ["look_where"])

    def test_auto_greet_shows_strangers_too_until_they_go(self):
        room = Room(self, (STRANGER, 10, 0, 0.2))
        room.greeter.watch(True)
        self.wait_for(lambda: self.marks(room) == [False])
        time.sleep(1.2)
        self.assertEqual(self.marks(room), [False])  # Still there: they don't blink between looks.
        room.people = []
        self.wait_for(lambda: self.marks(room) is None, 0.5 + LATE + 0.4)
        room.people = [(STRANGER, 10, 0, 0.2)]
        self.wait_for(lambda: self.marks(room))
        room.greeter.watch(False)
        self.assertIsNone(self.marks(room))
        time.sleep(0.6)
        self.assertIsNone(self.marks(room))

    def test_only_the_face_being_followed_is_marked(self):
        room = self.following((STRANGER, -12, 0, 0.3), (ADA, 12, 0, 0.2), (BO, 0, 0, 0.1))
        self.wait_for(lambda: self.marks(room) == [False, True, False])
        end = time.monotonic() + RECOGNISE_EVERY + 1
        while time.monotonic() < end:
            self.assertEqual(self.marks(room), [False, True, False])
            time.sleep(0.05)
        room.greeter.watch(True)  # Together there is one set, with the same mark.
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            self.assertEqual(self.marks(room), [False, True, False])
            time.sleep(0.05)
        self.assertEqual([face["name"] for face in room.greeter.test()["seen"]], [None, "Ada", "Bo"])
        self.assertEqual(self.marks(room), [False, True, False])
        room.people = [room.people[0], room.people[2]]
        self.wait_for(lambda: self.marks(room) == [False, False], 1)  # Nobody has taken her place yet.

    def test_strangers_are_outlined_but_not_marked_while_following(self):
        room = self.following((STRANGER, 10, 0, 0.3))
        self.wait_for(lambda: self.marks(room) == [False])
        time.sleep(1.5)
        self.assertEqual(self.marks(room), [False])

    def test_taken_away_promptly(self):
        def nobody(room):
            room.people = []

        def camera(room):
            room.broken = "no camera"

        def hands(room):
            room.rover.look(10, 0)

        for change in (nobody, camera, hands, lambda room: room.greeter.follow(False),
                       lambda room: [room.greeter.remove(person["id"]) for person in room.greeter.people()],
                       lambda room: room.greeter.pause(True)):
            with self.subTest(change), mock.patch("rover.faces.log"):
                room = self.following((ADA, 10, 0, 0.2))
                self.wait_for(lambda: self.marks(room) == [True])
                change(room)
                self.wait_for(lambda: self.marks(room) is None, 0.7)
                for _ in range(8):
                    self.assertIsNone(self.marks(room))
                    time.sleep(0.05)
                room.greeter.follow(False)

    def test_who_is_there_still_shows_while_following_waits_for_hands(self):
        room = self.following((ADA, 10, 0, 0.2))
        self.wait_for(lambda: self.marks(room))
        room.rover.look(0, 0)
        self.wait_for(lambda: self.marks(room) is None, 0.5)
        room.greeter.test()
        time.sleep(1)
        self.assertEqual(self.marks(room), [False])

    def test_a_slow_look_holds_nothing_up_and_old_outlines_go(self):
        room = self.following((ADA, 10, 0, 0.2))
        self.wait_for(lambda: self.marks(room) == [True])
        room.ready.clear()
        used = len(room.used)
        self.wait_for(lambda: len(room.used) > used)
        started, slowest = time.monotonic(), 0
        while time.monotonic() - started < OUTLINE_FOLLOWED + 0.2:
            asked = time.monotonic()
            shown = self.marks(room)
            slowest = max(slowest, time.monotonic() - asked)
            time.sleep(0.02)
        self.assertLess(slowest, 0.1)
        self.assertIsNone(shown)
        self.assertTrue(room.greeter._engine_lock.locked())  # The look was going on all that time.
        room.ready.set()
        self.wait_for(lambda: self.marks(room) == [True])

        room.ready.clear()
        used = len(room.used)
        self.wait_for(lambda: len(room.used) > used)
        room.greeter.follow(False)  # Before the look is done.
        room.ready.set()
        for _ in range(8):
            self.assertIsNone(self.marks(room))
            time.sleep(0.05)

    def test_pointing_remembers_the_turn_before_while_pictures_are_late(self):
        rover = Rover(pan_tilt=simulator.PanTilt(), camera=mock.Mock(late=0.15))
        rate = SERVO_SPEED * SERVO_SCALE  # degrees per second
        with mock.patch("rover.robot.time.monotonic") as clock:
            def at(when):
                clock.return_value = when
                return rover.pointing()[0]

            clock.return_value = 10.0
            rover._point(10, 0)
            self.assertAlmostEqual(at(10.1), 0)  # The picture is from before it set off.
            before = at(10.2)
            self.assertAlmostEqual(before, 0.05 * rate)
            rover._point(20, 0)
            self.assertAlmostEqual(at(10.2), before)  # A new turn doesn't change where it was.
            self.assertAlmostEqual(at(10.34), 10)
            self.assertAlmostEqual(at(10.4), 10 + 0.05 * rate)
            seen = [at(10.2 + i / 100) for i in range(50)]
            self.assertEqual(seen, sorted(seen))
            self.assertAlmostEqual(seen[-1], 20)
            for i in range(100):  # A long time of turning, as when somebody holds the pad.
                clock.return_value = 11 + i * 0.05
                rover._point(20 - i / 2, 0)
            self.assertAlmostEqual(at(15.95), 20 - 96 / 2, delta=0.6)
            self.assertLessEqual(len(rover._swings), SWINGS_KEPT)

    def test_pointing_follows_the_mount_and_the_whole_robot(self):
        room = Room(self)
        room.rover.look(30, 0)
        middle = 0
        end = time.monotonic() + 0.8
        while time.monotonic() < end:
            pan, there = room.rover.pointing()[0], room.camera()[0]
            self.assertAlmostEqual(pan, there, delta=4)
            middle += 5 < pan < 25
            time.sleep(0.005)
        self.assertGreater(middle, 5)  # It doesn't jump there.
        rover = simulator.connect()
        rover.start()
        self.addCleanup(rover.close)
        rover.drive(1, 0, 0.5, "tablet", 1, 1)  # Turn right on the spot.
        self.wait_for(lambda: rover.pointing()[0] < -10)
        before = rover.pointing()[0]
        rover.reset_map()  # Outlines must not jump when somebody restarts the map.
        self.assertAlmostEqual(rover.pointing()[0], before, delta=15)
        self.assertAlmostEqual(rover._pose[2], 0, delta=0.2)


class PracticePersonTest(unittest.TestCase):
    def test_followed_until_they_leave(self):
        rover = simulator.connect()
        rover.start()
        self.addCleanup(rover.close)
        person = rover.camera.person
        self.assertEqual(rover.camera.faces(), [])
        self.assertNotIn(b"<circle", rover.camera.frame(0)[1])
        rover.greeter.save("", "Ada", "", b"photo")
        self.assertEqual(len(rover.camera.faces()), 1)
        self.assertIn(b"<circle", rover.camera.frame(0)[1])
        rover.greeter.follow(True)
        self.addCleanup(rover.greeter.follow, False)

        def wait_for(check):
            end = time.monotonic() + 6
            while not check():
                self.assertLess(time.monotonic(), end)
                time.sleep(0.02)

        person.since = time.monotonic() - 5
        wait_for(lambda: rover._wanted_look[0] > 25)  # They walk to the left.
        self.assertGreater(rover._wanted_look[1], 5)  # Their head is above the camera.
        person.since = time.monotonic() - 29
        wait_for(lambda: rover._wanted_look == (0, 0))
        person.since = time.monotonic() - 40.5
        wait_for(lambda: rover._following)  # They come back.


if __name__ == "__main__":
    unittest.main()
