"""A pretend robot in a pretend room, for trying the web page without hardware.

The parts below have the same names as the pi-top SDK ones that robot.py uses,
so practice mode runs the same code as the real robot.
"""

import math
import random
import tempfile
import time
from pathlib import Path

from .faces import Greeter
from .robot import DISTANCE_MAX, SERVO_SCALE, Gauge, Output, Rover

# Coloured posts in the room: metres forward, metres left, colour.
POSTS = [
    (2.0, 0.0, "#e4572e"), (1.6, 1.3, "#f3a712"), (1.6, -1.3, "#4a7fd6"),
    (0.0, 1.8, "#76b041"), (0.0, -1.8, "#a259c4"), (-1.8, 0.9, "#17b2a6"),
    (-1.8, -0.9, "#e0569b"),
]
FIELD_OF_VIEW = math.radians(60)
WIDTH, HEIGHT = 640, 480


class Motor:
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


class Servo:
    angle_range = (-90, 90)
    target_speed = 50
    target_angle = 0


class PanTilt:
    def __init__(self):
        self.pan_servo = Servo()
        self.tilt_servo = Servo()


class Camera:
    """Draws what the robot would see, as an SVG picture."""

    content_type = "image/svg+xml"
    problem = None
    waking = False

    def __init__(self, pan_tilt):
        self._pan_tilt = pan_tilt
        self.rover = None

    def frame(self, after, timeout=1.0):
        time.sleep(1 / 20)
        x, y, heading = self.rover._pose
        facing = heading + math.radians(self._pan_tilt.pan_servo.target_angle * SERVO_SCALE)
        tilt = math.radians(-self._pan_tilt.tilt_servo.target_angle * SERVO_SCALE)
        focal = WIDTH / 2 / math.tan(FIELD_OF_VIEW / 2)
        horizon = HEIGHT / 2 + focal * math.tan(tilt)

        shapes = []
        for post_x, post_y, colour in POSTS:
            dx, dy = post_x - x, post_y - y
            depth = dx * math.cos(facing) + dy * math.sin(facing)
            left = -dx * math.sin(facing) + dy * math.cos(facing)
            if depth > 0.15:
                scale = focal / depth
                shapes.append((depth, '<rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" rx="{:.1f}" fill="{}"/>'.format(
                    WIDTH / 2 - (left + 0.09) * scale, horizon - 0.4 * scale,
                    0.18 * scale, 0.52 * scale, 0.03 * scale, colour)))
        shapes.sort(reverse=True)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            '<rect width="{w}" height="{h}" fill="#dfe6ea"/>'
            '<rect y="{y:.1f}" width="{w}" height="2000" fill="#b99a78"/>{shapes}</svg>'
        ).format(w=WIDTH, h=HEIGHT, y=horizon, shapes="".join(s for _, s in shapes))
        return after + 1, svg.encode()


def pretend_distance(rover):
    """How far the nearest post is, in the sensor's narrow view ahead."""
    x, y, heading = rover._pose
    nearest = DISTANCE_MAX
    for post_x, post_y, _ in POSTS:
        dx, dy = post_x - x, post_y - y
        ahead = dx * math.cos(heading) + dy * math.sin(heading)
        aside = abs(-dx * math.sin(heading) + dy * math.cos(heading))
        if ahead > 0 and aside < 0.09 + ahead * 0.13:
            nearest = min(nearest, max(0.02, ahead - 0.05))
    return round(nearest, 2) if nearest < DISTANCE_MAX else None


class PretendFaces:
    """Finds a "face" in any photo. The camera then sees whoever was added last."""

    def __init__(self):
        self._in_view = []

    def learn(self, photo):
        numbers = [random.gauss(0, 1) for _ in range(128)]
        length = math.sqrt(sum(n * n for n in numbers))
        self._in_view = [[n / length for n in numbers]]
        return self._in_view[0], photo

    def look(self, picture):
        return self._in_view


def pretend_to_speak(text):
    print('Robot says: "{}"'.format(text), flush=True)
    time.sleep(min(4, 0.5 + len(text) * 0.06))


def connect():
    pan_tilt = PanTilt()
    camera = Camera(pan_tilt)
    folder = tempfile.TemporaryDirectory()  # Practice settings are forgotten.
    focal = WIDTH / 2 / math.tan(FIELD_OF_VIEW / 2)
    guide_file = Path(folder.name) / "guide.json"
    guide_file.write_text('{"height": 0.12, "tilt": 0, "width": 0.2}')
    rover = Rover(drive=Drive(), pan_tilt=pan_tilt, camera=camera,
                  voice=Output("voice", pretend_to_speak),
                  battery=Gauge("battery", lambda: {"percent": 76, "charging": False}, 10),
                  lens=[focal, focal, WIDTH / 2, HEIGHT / 2, 0, 0, 0, 0, 0],
                  guide_file=guide_file, simulated=True)
    camera.rover = rover
    rover.practice_folder = folder
    rover.power_off = lambda: print("A real robot would turn off now.", flush=True)
    rover.distance = Gauge("distance", lambda: pretend_distance(rover), 0.1)
    rover.greeter = Greeter(lambda: "room", rover.greet, PretendFaces, folder.name)
    return rover
