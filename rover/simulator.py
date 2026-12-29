"""A pretend robot in a pretend room, for trying the web page without hardware.

The parts below have the same names as the pi-top SDK ones that robot.py uses,
so practice mode runs the same code as the real robot.
"""

import math
import random
import tempfile
import threading
import time
from pathlib import Path

from .balls import BALL, LENS_TO_FRONT, BallChase
from .faces import Greeter
from .robot import DISTANCE_MAX, SERVO_SCALE, Gauge, Output, Rover
from .room import FOCAL, HEIGHT, WIDTH, Eye, Room
from .selfdrive import SelfDriving

HEIGHT_OF_LENS = 0.12  # metres above the floor
STEP = 0.02, 0.1  # The most, in metres and radians, that the robot moves between looks for a wall.


class Motor:
    grip = 1.0  # Below 1, the wheel slips on the motor, which the counter can't see.

    def __init__(self, settle=lambda: None):
        self._settle = settle  # Works out how far the robot has got, and so whether anything held it back.
        self.held = 0.0  # How much less than "exact" the wheel has turned, as something was in the way.
        self._speed = 0.0
        self._travelled = 0.0
        self._since = time.monotonic()

    def run(self, speed):
        self._travelled = self.exact
        self._since = time.monotonic()
        self._speed = speed

    @property
    def exact(self):
        """How far it would have turned with nothing in the way."""
        return self._travelled + self._speed * (time.monotonic() - self._since)

    @property
    def distance(self):
        step = math.pi * 0.07 / 10  # The real counter moves in 0.1 turns.
        self._settle()
        return round((self.exact - self.held) / step) * step


class Drive:
    wheel_separation = 0.163
    max_motor_speed = 0.417
    max_robot_angular_speed = max_motor_speed / (wheel_separation / 2)

    def __init__(self, room=None):
        """Without a room, there is nothing to bump into."""
        self._room = room
        self._moving = threading.RLock()
        self._at = (0.0, 0.0, 0.0)
        self.left_motor = Motor(self.where)
        self.right_motor = Motor(self.where)
        self._seen = 0.0, 0.0  # How far the motors had turned, last time.

    def robot_move(self, linear_speed, angular_speed):
        difference = angular_speed * self.wheel_separation / 2
        left, right = linear_speed - difference, linear_speed + difference
        shrink = max(1, abs(left) / self.max_motor_speed, abs(right) / self.max_motor_speed)
        with self._moving:
            self.where()  # Up to now it went at the old speed.
            self.left_motor.run(left / shrink)
            self.right_motor.run(right / shrink)
        time.sleep(0.08)  # The real one takes this long.

    def stop(self):
        self.robot_move(0, 0)

    def put(self, x, y, heading=0.0):
        """Pick the robot up and put it down somewhere else."""
        with self._moving:
            self.where()
            self._at = (x, y, heading)

    def where(self):
        """Where the robot really is: metres forward and left of where it started, and radians left.

        The robot itself doesn't know this. Its map is only what its wheels and gyroscope tell it.
        """
        with self._moving:
            motors = self.left_motor, self.right_motor
            now = tuple(motor.exact for motor in motors)
            left, right = (new - old for new, old in zip(now, self._seen))
            self._seen = now
            if self._room is None or not (left or right):
                return self._at
            ahead = (left * motors[0].grip + right * motors[1].grip) / 2
            turned = (right * motors[1].grip - left * motors[0].grip) / self.wheel_separation
            steps = math.ceil(max(abs(ahead) / STEP[0], abs(turned) / STEP[1], 1))
            x, y, heading = self._at
            for _ in range(steps):
                way = heading + turned / steps / 2
                heading += turned / steps
                there = self._room.move(x, y, x + ahead / steps * math.cos(way), y + ahead / steps * math.sin(way))
                if there is not None:
                    x, y = there
                    continue
                for motor in motors:  # It can still turn, but not go on.
                    motor.held += (left + right) / 2 / steps
            self._at = (x, y, heading)
            return self._at

    def gyroscope(self):
        """How fast the robot really turns, in degrees per second."""
        left, right = (motor._speed * motor.grip for motor in (self.left_motor, self.right_motor))
        return 0.0, 0.0, math.degrees((right - left) / self.wheel_separation)


class Servo:
    angle_range = (-90, 90)
    target_speed = 50

    def __init__(self):
        self._from = self._target = 0
        self._since = time.monotonic()

    @property
    def target_angle(self):
        return self._target

    @target_angle.setter
    def target_angle(self, angle):
        self._from, self._since, self._target = self.angle, time.monotonic(), angle

    @property
    def angle(self):
        """Where it has got to. Like a real one, it takes time to turn."""
        turned = self.target_speed * (time.monotonic() - self._since)
        return self._from + max(-turned, min(turned, self._target - self._from))


class PanTilt:
    def __init__(self):
        self.pan_servo = Servo()
        self.tilt_servo = Servo()


class Person:
    """A small child who walks about in the room, goes out of the door for a while, and comes back."""

    HEAD = 0.52  # metres from the floor to the middle of the head
    SIZE = 0.1  # metres from the middle to the edge, seen from above
    # Seconds since they came in, and where they are then: metres forward and left.
    WALK = [(0, 1.4, 0), (4, 1.4, 0), (8, 1.07, 0.9), (10, 1.07, 0.9), (16, 1.07, -0.9), (18, 1.07, -0.9),
            (22, 1.4, 0), (25, 0.7, 1.3), (27, 0.7, 2.4), (29, 1.7, 2.5), (35, 1.7, 2.5), (37, 0.7, 2.4),
            (39, 0.7, 1.3), (42, 1.4, 0)]

    def __init__(self):
        self.since = None  # Nobody is there until someone is added in Faces.

    def place(self):
        """Metres forward and left of where the robot started, or None."""
        if self.since is None:
            return None
        now = (time.monotonic() - self.since) % self.WALK[-1][0]
        for (start, *here), (end, *there) in zip(self.WALK, self.WALK[1:]):
            if now < end:
                return tuple(a + (b - a) * (now - start) / (end - start) for a, b in zip(here, there))


class Ball:
    """A ball on the floor. Given a second place, it rolls there and back now and then."""

    STAYS, ROLLS = 20, 2  # Seconds that it lies still, and that it takes to roll.

    def __init__(self, paint, *places):
        self.paint = paint
        self._places = places
        self._since = time.monotonic()

    def place(self):
        """Metres forward and left of where the robot started."""
        trip, now = divmod((time.monotonic() - self._since) / (self.STAYS + self.ROLLS), 1)
        start, end = (self._places[int(trip + i) % len(self._places)] for i in (0, 1))
        rolled = max(0, now * (self.STAYS + self.ROLLS) - self.STAYS) / self.ROLLS
        return tuple(a + (b - a) * rolled for a, b in zip(start, end))


class Camera:
    """Draws what the robot would see, as an SVG picture."""

    content_type = "image/svg+xml"
    problem = None
    waking = False

    def __init__(self, pan_tilt, drive, room):
        self._pan_tilt = pan_tilt
        self._drive = drive
        self._room = room
        self.person = room.person
        self.balls = room.balls
        self._resting = False

    def rest(self):
        self._resting = True

    def resume(self):
        self._resting = False

    def _eye(self):
        x, y, heading = self._drive.where()
        pan, tilt = (math.radians(servo.angle * SERVO_SCALE)
                     for servo in (self._pan_tilt.pan_servo, self._pan_tilt.tilt_servo))
        return Eye(x, y, HEIGHT_OF_LENS, heading + pan, -tilt)

    def faces(self):
        """The boxes round the faces in view, as FaceEngine.find() gives them."""
        if self._resting:
            return None
        place, eye = self.person.place(), self._eye()
        head = place and (*place, Person.HEAD)
        seen = head and eye.spot(head)
        if not seen or self._room.hides(eye.at, head):
            return []
        across, down, scale = seen
        if not (0 < across < WIDTH and 0 < down < HEIGHT):
            return []
        half = 0.09 * scale
        return [((across - half) / WIDTH, (down - half) / HEIGHT, 2 * half / WIDTH, 2 * half / HEIGHT)]

    def picture(self, after, timeout=1.0):
        """For the pretend ball finder: the balls in view, as a colour and the box round each."""
        if self._resting:
            return None
        seen, eye = [], self._eye()
        for colour, ball in self.balls.items():
            place = (*ball.place(), BALL / 2)
            spot = eye.spot(place)
            if not spot or self._room.hides(eye.at, place):
                continue
            across, down, scale = spot
            half = BALL / 2 * scale
            box = (across - half) / WIDTH, (down - half) / HEIGHT, 2 * half / WIDTH, 2 * half / HEIGHT
            if box[0] > 0 and box[1] > 0 and box[0] + box[2] < 1 and box[1] + box[3] < 1:
                seen.append((colour, box))
        return after + 1, seen, time.monotonic()

    def _draw_ball(self, eye, ball):
        """Its low corner, its high corner and its shapes, as Room.draw() wants them."""
        x, y = ball.place()
        size = BALL / 2
        spot, floor = eye.spot((x, y, size)), eye.spot((x, y, 0))
        shapes = ""
        if spot and floor:
            across, down, scale = spot
            r = size * scale
            shapes = ('<ellipse cx="{:.1f}" cy="{:.1f}" rx="{:.1f}" ry="{:.1f}" fill="#000" opacity=".25"/>'
                      '<ellipse cx="{:.1f}" cy="{:.1f}" rx="{r:.1f}" ry="{r:.1f}" fill="{}"/>'
                      '<ellipse cx="{:.1f}" cy="{:.1f}" rx="{s:.1f}" ry="{s:.1f}" fill="#fff" opacity=".5"/>').format(
                floor[0], floor[1], 1.2 * r, 0.4 * r, across, down, ball.paint,
                across - 0.3 * r, down - 0.4 * r, r=r, s=0.2 * r)
        return (x - size, y - size, 0), (x + size, y + size, BALL), shapes

    def _draw_person(self, eye, x, y):
        spot, feet = eye.spot((x, y, Person.HEAD)), eye.spot((x, y, 0))
        shapes = ""
        if spot and feet:
            across, head, scale = spot
            size, foot = 0.1 * scale, feet[1]
            waist = head + size + (foot - head - size) * 0.55
            shapes = (
                '<g><path d="M{:.1f} {:.1f}H{:.1f}L{:.1f} {foot:.1f}H{:.1f}z" fill="#54506a"/>'
                '<rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" rx="{:.1f}" fill="#c98f2c"/>'
                '<circle cx="{:.1f}" cy="{:.1f}" r="{:.1f}" fill="#f2c9a1"/>'
                '<circle cx="{:.1f}" cy="{y:.1f}" r="{r:.1f}"/><circle cx="{:.1f}" cy="{y:.1f}" r="{r:.1f}"/></g>'
            ).format(across - 1.1 * size, waist - 0.3 * size, across + 1.1 * size, feet[0] + 0.9 * size, feet[0] - 0.9 * size,
                     across - 1.3 * size, head + size, 2.6 * size, waist - head - size, 0.6 * size, across, head, size,
                     across - 0.35 * size, across + 0.35 * size, foot=foot, y=head - 0.1 * size, r=0.12 * size)
        return (x - Person.SIZE, y - Person.SIZE, 0), (x + Person.SIZE, y + Person.SIZE, Person.HEAD + 0.1), shapes

    def frame(self, after, timeout=1.0):
        if self._resting:
            return None
        time.sleep(1 / 20)
        eye, place = self._eye(), self.person.place()
        others = [self._draw_ball(eye, ball) for ball in self.balls.values()]
        if place:
            others.append(self._draw_person(eye, *place))
        return after + 1, self._room.draw(eye, others).encode()


def pretend_distance(drive, room):
    """How far the nearest thing is, in the sensor's narrow view ahead."""
    x, y, heading = drive.where()
    cos, sin = math.cos(heading), math.sin(heading)
    nearest = room.distance(x + LENS_TO_FRONT * cos, y + LENS_TO_FRONT * sin, heading)
    for ball in room.balls.values():
        there_x, there_y = ball.place()
        dx, dy = there_x - x, there_y - y
        ahead, aside = dx * cos + dy * sin, abs(dy * cos - dx * sin)
        if 0 < ahead < 0.5 and aside < 0.05:  # It only notices something so small close up.
            nearest = min(nearest, ahead - LENS_TO_FRONT - BALL / 2)
    return round(max(0.02, nearest), 2) if nearest < DISTANCE_MAX else None


class PretendFaces:
    """Finds a "face" in any photo. Whoever was added last then walks about in the room.

    The camera's "picture" is a list of the boxes round the faces it can see.
    """

    def __init__(self, person):
        self._person = person
        self._print = None

    def learn(self, photo):
        numbers = [random.gauss(0, 1) for _ in range(128)]
        length = math.sqrt(sum(n * n for n in numbers))
        self._print = [n / length for n in numbers]
        self._person.since = time.monotonic()
        return self._print, photo

    def look_where(self, picture):
        return [(self._print, box) for box in picture]

    def find(self, picture):
        return picture


class PretendBallFinder:
    """The practice camera's "picture" already says where the balls are."""

    def find(self, picture, colour):
        return [box for seen, box in picture if seen == colour]


def pretend_to_speak(text, over):
    print('Robot says: "{}"'.format(text), flush=True)
    over.wait(min(4, 0.5 + len(text) * 0.06))


def connect():
    room = Room(Person(), {"pink": Ball("#e8506e", (1.0, 0.35), (1.2, 0.75)), "blue": Ball("#1b3f9c", (1.3, -0.3)),
                           "green": Ball("#22b25f", (0.75, -0.3))})
    pan_tilt, drive = PanTilt(), Drive(room)
    camera = Camera(pan_tilt, drive, room)
    folder = tempfile.TemporaryDirectory()  # Practice settings are forgotten.
    guide_file = Path(folder.name) / "guide.json"
    guide_file.write_text('{{"height": {}, "tilt": 0, "width": 0.2}}'.format(HEIGHT_OF_LENS))
    rover = Rover(drive=drive, pan_tilt=pan_tilt, camera=camera, gyro=drive.gyroscope,
                  voice=Output("voice", pretend_to_speak),
                  battery=Gauge("battery", lambda: {"percent": 76, "charging": False}, 10),
                  lens=[FOCAL, FOCAL, WIDTH / 2, HEIGHT / 2, 0, 0, 0, 0, 0],
                  guide_file=guide_file, gyro_file=Path(folder.name) / "gyro.json", simulated=True)
    rover.practice_folder = folder
    rover.power_off = lambda: print("A real robot would turn off now.", flush=True)
    # The real one takes about this long to start again.
    rover.distance = Gauge("distance", lambda: pretend_distance(drive, room), 0.1, start=lambda: time.sleep(0.5))
    rover.greeter = Greeter(camera.faces, rover.greet, lambda: PretendFaces(camera.person), folder.name, mount=rover)
    rover.self_driving = SelfDriving(rover, lambda colour: BallChase(colour, PretendBallFinder()))
    return rover
