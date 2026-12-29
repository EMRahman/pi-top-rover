"""A pretend robot in a pretend room, for trying the web page without hardware.

The parts below have the same names as the pi-top SDK ones that robot.py uses,
so practice mode runs the same code as the real robot.
"""

import math
import random
import tempfile
import time
from pathlib import Path

from .balls import BALL, LENS_TO_FRONT, BallChase
from .faces import Greeter
from .robot import DISTANCE_MAX, SERVO_SCALE, Gauge, Output, Rover
from .selfdrive import SelfDriving

# Coloured posts in the room: metres forward, metres left, colour.
POSTS = [
    (2.0, 0.0, "#e4572e"), (1.6, 1.3, "#f3a712"), (1.6, -1.3, "#4a7fd6"),
    (0.0, 1.8, "#76b041"), (0.0, -1.8, "#a259c4"), (-1.8, 0.9, "#17b2a6"),
    (-1.8, -0.9, "#e0569b"),
]
FIELD_OF_VIEW = math.radians(60)
HEIGHT_OF_LENS = 0.12  # metres above the floor
WIDTH, HEIGHT = 640, 480
FOCAL = WIDTH / 2 / math.tan(FIELD_OF_VIEW / 2)


class Motor:
    grip = 1.0  # Below 1, the wheel slips on the motor, which the counter can't see.

    def __init__(self):
        self._speed = 0.0
        self._travelled = 0.0
        self._since = time.monotonic()

    def run(self, speed):
        self._travelled = self.exact
        self._since = time.monotonic()
        self._speed = speed

    @property
    def exact(self):
        return self._travelled + self._speed * (time.monotonic() - self._since)

    @property
    def distance(self):
        step = math.pi * 0.07 / 10  # The real counter moves in 0.1 turns.
        return round(self.exact / step) * step


class Drive:
    wheel_separation = 0.163
    max_motor_speed = 0.417
    max_robot_angular_speed = max_motor_speed / (wheel_separation / 2)

    def __init__(self):
        self.left_motor = Motor()
        self.right_motor = Motor()

    def robot_move(self, linear_speed, angular_speed):
        difference = angular_speed * self.wheel_separation / 2
        left, right = linear_speed - difference, linear_speed + difference
        shrink = max(1, abs(left) / self.max_motor_speed, abs(right) / self.max_motor_speed)
        self.left_motor.run(left / shrink)
        self.right_motor.run(right / shrink)
        time.sleep(0.08)  # The real one takes this long.

    def stop(self):
        self.robot_move(0, 0)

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
    """Someone who walks about in the room, goes away for a while, and comes back."""

    DISTANCE = 1.4  # metres from where the robot starts
    HEAD = 0.4  # metres above the camera
    # Seconds since they came in, and which way they are then, in degrees left.
    WALK = [(0, 0), (4, 0), (8, 40), (10, 40), (16, -40), (18, -40), (22, 0), (29, 150), (35, 150), (42, 0)]

    def __init__(self):
        self.since = None  # Nobody is there until someone is added in Faces.

    def place(self):
        """Metres forward and left of where the robot started, or None."""
        if self.since is None:
            return None
        now = (time.monotonic() - self.since) % self.WALK[-1][0]
        for (start, a), (end, b) in zip(self.WALK, self.WALK[1:]):
            if now < end:
                angle = math.radians(a + (b - a) * (now - start) / (end - start))
                return self.DISTANCE * math.cos(angle), self.DISTANCE * math.sin(angle)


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

    def __init__(self, pan_tilt):
        self._pan_tilt = pan_tilt
        self.rover = None
        self.person = Person()
        self.balls = {"pink": Ball("#e8506e", (1.0, 0.35), (1.2, 0.75)), "blue": Ball("#1b3f9c", (1.3, -0.3)),
                      "green": Ball("#22b25f", (0.75, -0.3))}
        self._resting = False

    def rest(self):
        self._resting = True

    def resume(self):
        self._resting = False

    def _see(self, there_x, there_y):
        """Where something in the room is: how far, pixels across, and pixels in a metre."""
        x, y, heading = self.rover._pose
        facing = heading + math.radians(self._pan_tilt.pan_servo.angle * SERVO_SCALE)
        dx, dy = there_x - x, there_y - y
        depth = dx * math.cos(facing) + dy * math.sin(facing)
        left = -dx * math.sin(facing) + dy * math.cos(facing)
        if depth <= 0.15:
            return None
        return depth, WIDTH / 2 - left * FOCAL / depth, FOCAL / depth

    def _horizon(self):
        return HEIGHT / 2 + FOCAL * math.tan(math.radians(-self._pan_tilt.tilt_servo.angle * SERVO_SCALE))

    def faces(self):
        """The boxes round the faces in view, as FaceEngine.find() gives them."""
        if self._resting:
            return None
        place = self.person.place()
        seen = place and self._see(*place)
        if not seen:
            return []
        _, across, scale = seen
        down = self._horizon() - Person.HEAD * scale
        if not (0 < across < WIDTH and 0 < down < HEIGHT):
            return []
        half = 0.09 * scale
        return [((across - half) / WIDTH, (down - half) / HEIGHT, 2 * half / WIDTH, 2 * half / HEIGHT)]

    def picture(self, after, timeout=1.0):
        """For the pretend ball finder: the balls in view, as a colour and the box round each."""
        if self._resting:
            return None
        seen = []
        for colour, (_, across, down, half) in self._balls_in_view():
            box = (across - half) / WIDTH, (down - half) / HEIGHT, 2 * half / WIDTH, 2 * half / HEIGHT
            if box[0] > 0 and box[1] > 0 and box[0] + box[2] < 1 and box[1] + box[3] < 1:
                seen.append((colour, box))
        return after + 1, seen, time.monotonic()

    def _balls_in_view(self):
        """Each ball's colour, and its distance, place and size in the picture."""
        for colour, ball in self.balls.items():
            seen = self._see(*ball.place())
            if seen:
                depth, across, scale = seen
                yield colour, (depth, across, self._horizon() + (HEIGHT_OF_LENS - BALL / 2) * scale, BALL / 2 * scale)

    def _draw_ball(self, colour, across, down, size):
        return ('<ellipse cx="{:.1f}" cy="{:.1f}" rx="{r:.1f}" ry="{r:.1f}" fill="{}"/>'
                '<ellipse cx="{:.1f}" cy="{:.1f}" rx="{s:.1f}" ry="{s:.1f}" fill="#fff" opacity=".5"/>').format(
            across, down, self.balls[colour].paint, across - 0.3 * size, down - 0.4 * size, r=size, s=0.2 * size)

    def _draw_person(self, across, horizon, scale):
        head, size = horizon - Person.HEAD * scale, 0.1 * scale
        return (
            '<g><rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" rx="{:.1f}" fill="#3b6ea5"/>'
            '<circle cx="{:.1f}" cy="{:.1f}" r="{:.1f}" fill="#f2c9a1"/>'
            '<circle cx="{:.1f}" cy="{y:.1f}" r="{r:.1f}"/><circle cx="{:.1f}" cy="{y:.1f}" r="{r:.1f}"/></g>'
        ).format(across - 1.3 * size, head + size, 2.6 * size, 0.42 * scale, 0.6 * size, across, head, size,
                 across - 0.35 * size, across + 0.35 * size, y=head - 0.1 * size, r=0.12 * size)

    def frame(self, after, timeout=1.0):
        if self._resting:
            return None
        time.sleep(1 / 20)
        horizon = self._horizon()
        shapes = []
        place = self.person.place()
        person = place and self._see(*place)
        if person:
            depth, across, scale = person
            shapes.append((depth, self._draw_person(across, horizon, scale)))
        for colour, (depth, *where) in self._balls_in_view():
            shapes.append((depth, self._draw_ball(colour, *where)))
        for post_x, post_y, colour in POSTS:
            post = self._see(post_x, post_y)
            if post:
                depth, across, scale = post
                shapes.append((depth, '<rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" rx="{:.1f}" fill="{}"/>'.format(
                    across - 0.09 * scale, horizon - 0.4 * scale,
                    0.18 * scale, 0.52 * scale, 0.03 * scale, colour)))
        shapes.sort(reverse=True)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            '<rect width="{w}" height="{h}" fill="#dfe6ea"/>'
            '<rect y="{y:.1f}" width="{w}" height="2000" fill="#b99a78"/>{shapes}</svg>'
        ).format(w=WIDTH, h=HEIGHT, y=horizon, shapes="".join(s for _, s in shapes))
        return after + 1, svg.encode()


def pretend_distance(rover):
    """How far the nearest post or ball is, in the sensor's narrow view ahead."""
    x, y, heading = rover._pose

    def look(there_x, there_y):
        dx, dy = there_x - x, there_y - y
        return dx * math.cos(heading) + dy * math.sin(heading), abs(-dx * math.sin(heading) + dy * math.cos(heading))

    nearest = DISTANCE_MAX
    for post_x, post_y, _ in POSTS:
        ahead, aside = look(post_x, post_y)
        if ahead > 0 and aside < 0.09 + ahead * 0.13:
            nearest = min(nearest, max(0.02, ahead - 0.05))
    for ball in rover.camera.balls.values():
        ahead, aside = look(*ball.place())
        if 0 < ahead < 0.5 and aside < 0.05:  # It only notices something so small close up.
            nearest = min(nearest, max(0.02, ahead - LENS_TO_FRONT - BALL / 2))
    return round(nearest, 2) if nearest < DISTANCE_MAX else None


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
    pan_tilt = PanTilt()
    camera = Camera(pan_tilt)
    folder = tempfile.TemporaryDirectory()  # Practice settings are forgotten.
    guide_file = Path(folder.name) / "guide.json"
    guide_file.write_text('{{"height": {}, "tilt": 0, "width": 0.2}}'.format(HEIGHT_OF_LENS))
    drive = Drive()
    rover = Rover(drive=drive, pan_tilt=pan_tilt, camera=camera, gyro=drive.gyroscope,
                  voice=Output("voice", pretend_to_speak),
                  battery=Gauge("battery", lambda: {"percent": 76, "charging": False}, 10),
                  lens=[FOCAL, FOCAL, WIDTH / 2, HEIGHT / 2, 0, 0, 0, 0, 0],
                  guide_file=guide_file, gyro_file=Path(folder.name) / "gyro.json", simulated=True)
    camera.rover = rover
    rover.practice_folder = folder
    rover.power_off = lambda: print("A real robot would turn off now.", flush=True)
    # The real one takes about this long to start again.
    rover.distance = Gauge("distance", lambda: pretend_distance(rover), 0.1, start=lambda: time.sleep(0.5))
    rover.greeter = Greeter(camera.faces, rover.greet, lambda: PretendFaces(camera.person), folder.name, mount=rover)
    rover.self_driving = SelfDriving(rover, lambda colour: BallChase(colour, PretendBallFinder()))
    return rover
