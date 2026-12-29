"""Chase a ball: finds a table tennis ball by its colour, and steers the robot to it.

What every self-driving feature needs, such as stopping safely, is in selfdrive.py. This is
only about balls. BallFinder looks at the pictures and needs OpenCV. BallChase decides which
ball it is, whether to believe it, and which way to go. It needs nothing but Python.
"""

import math

from .robot import LENS_SIZE, SLOW

# The colour of each ball. If the robot can't see a ball, or sees one that isn't there,
# change these: docs/GUIDE.md says how. The numbers are the ones a colour picker shows:
#   hue         which colour, in degrees round the colour wheel: 0 is red, 120 green, 240 blue.
#               The range goes up from the first number to the second, past 360 to 0 if need be.
#   strength    how strong the colour is at least, in percent. Grey and white are near 0.
#   brightness  how bright it is at least, in percent. Black is 0.
# They come from one photo of the balls, by lamplight, with room to spare: hue 0 to 10 for
# pink (it looks nearly red), 214 to 224 for blue and 130 to 156 for green.
COLOURS = {
    "pink": {"hue": (325, 14), "strength": 45, "brightness": 10},  # Skin and wood start at about 15.
    "blue": {"hue": (205, 240), "strength": 50, "brightness": 9},
    "green": {"hue": (105, 172), "strength": 35, "brightness": 8},
}

BALL = 0.04  # metres across
LOOK_SIZE = (480, 360)  # Pictures are made this small before looking for a ball.
SMALLEST = 7  # The fewest dots across that a ball may be in that. It is so small about 1.5 metres away.

# Is it round? These allow for the shine on a ball and the shadow under it.
LONGEST = 1.35  # How many times longer one way than the other it may be.
FILLED = (0.62, 0.92)  # How much of the box round it is filled. A perfect circle fills 0.79.
CROWDED = 0.5  # How much more of the same colour may be just around it, as a part of its own size.

# Is it on the floor, and as big as a ball would be there?
SIZE_SLACK = 0.15  # Its size may be this much out,
DOTS_SLACK = 1.5  # and this many dots of the small picture.
FLOOR_SLACK = 3.0  # degrees; the camera may be tilted this much more or less than it thinks.

# When to believe it.
SIGHTINGS = 3  # How many looks in a row must find it before the wheels may move.
MISSES = 2  # After this many looks in a row without it, it is lost and the wheels stop.
SAME_BALL = 12  # degrees; a ball this near where it just was is taken to be the same one.
SAME_GAP = 1.6  # It can't be this many times nearer or further than it just was.

# Getting there. The speeds are parts of full speed, as in robot.py.
LENS_TO_FRONT = 0.05  # metres from the camera's lens to the robot's front edge
ROLLED_AWAY = 0.08  # Once there, it sets off again when the ball is this many metres further off.
CLOSE_BY = 0.20  # When Auto-stop holds it this near the ball, or nearer, it has arrived.
SENSOR_ROOM = 0.05  # Once something is in the way, it needs this much more room to go on.
SENSOR_QUIET = 2.0  # Seconds the sensor must see nothing before the way counts as clear again. A hand on it looks the same.
TURN_FIRST = 25  # degrees; with the ball further to the side than this, it turns on the spot,
TURNED = 10  # until the ball is this near straight ahead.
SPIN = 0.08  # How fast it turns on the spot,
STEER = 0.10  # and the most it turns while driving. Faster would blur the picture.
LOOK_ASIDE = 22  # degrees; with the ball further to the side than this, the camera turns to it,
LOOK_AHEAD = 15  # and nearer the middle than this, it looks straight ahead again.
LOOK_STEP = 12  # degrees; the least that it is worth turning the camera.


def straighten(x, y, lens):
    """Where a dot at x, y in a picture of LENS_SIZE really is, without the bend of the lens.

    That is how far right and down it is, for each metre away. The page's project() goes the
    other way.
    """
    fx, fy, middle_x, middle_y, k1, k2, p1, p2, k3 = lens
    bent_x, bent_y = (x - middle_x) / fx, (y - middle_y) / fy
    right, down = bent_x, bent_y
    for _ in range(8):  # There is no formula for this, so come nearer step by step.
        r = right * right + down * down
        bend = 1 + r * (k1 + r * (k2 + r * k3))
        right, down = ((bent_x - 2 * p1 * right * down - p2 * (r + 2 * right * right)) / bend,
                       (bent_y - p1 * (r + 2 * down * down) - 2 * p2 * right * down) / bend)
    return right, down


def angle_between(one, other):
    """The angle between two directions from straighten(), in radians."""
    (a, b), (c, d) = one, other
    return math.atan2(math.sqrt((a - c) ** 2 + (b - d) ** 2 + (a * d - b * c) ** 2), a * c + b * d + 1)


def place(box, look, guide, lens):
    """Where a ball is, going by the box round it: degrees left, and metres from the robot's front.

    None if it isn't as big as a ball on the floor would be there. box is x, y, width and
    height as parts of the picture, look is which way the camera pointed, in degrees left and
    up, and guide has the camera's height and tilt.
    """
    wide, high = LENS_SIZE
    x, y, width, height = box[0] * wide, box[1] * high, box[2] * wide, box[3] * high
    middle_x, middle_y = x + width / 2, y + height / 2
    # In the shade underneath, the colour can be lost. So go by the longer way across.
    if width >= height:
        across = angle_between(straighten(x, middle_y, lens), straighten(x + width, middle_y, lens))
    else:
        across = angle_between(straighten(middle_x, y, lens), straighten(middle_x, y + height, lens))

    right, down = straighten(middle_x, middle_y, lens)
    nod = math.radians(look[1] + guide["tilt"])
    ahead, up = math.cos(nod) + down * math.sin(nod), math.sin(nod) - down * math.cos(nod)
    below = math.degrees(math.atan2(-up, math.hypot(ahead, right)))  # degrees below level

    # A ball that looks this big is this far away, and so must be this far below level.
    dots = DOTS_SLACK * wide / LOOK_SIZE[0] / max(width, height)
    drop = guide["height"] - BALL / 2
    low, most = (math.degrees(math.asin(max(-1.0, min(1.0, drop * math.sin(across * size / 2) / (BALL / 2)))))
                 for size in (max(0.1, 1 - SIZE_SLACK - dots), 1 + SIZE_SLACK + dots))
    if not min(low, most) - FLOOR_SLACK <= below <= max(low, most) + FLOOR_SLACK:
        return None
    away = BALL / 2 / math.sin(across / 2)
    along = math.sqrt(max(0.0, away * away - drop * drop))
    return look[0] - math.degrees(math.atan2(right, ahead)), max(0.0, along - LENS_TO_FRONT - BALL / 2)


class BallChase:
    """Keeps track of one ball, and says how to get to it. It never drives by itself.

    selfdrive.py calls look() with each new picture and then, once Go has been pressed, steer().
    """

    def __init__(self, colour, finder):
        if colour not in COLOURS:
            raise ValueError("Choose a pink, blue or green ball")
        self._colour = colour
        self._finder = finder
        self._left = None  # Which way the ball was last seen, in degrees left, as in Rover.pointing(),
        self._gap = 0.0  # and how far from the robot's front.
        self._sightings = 0  # How many in a row.
        self._misses = 0
        self._there = False
        self._held = False  # Something is too close to the distance sensor.
        self._quiet_since = None  # When the sensor stopped seeing anything.
        self._turning = False  # On the spot.
        self._pan = None  # Which way the camera was last asked to look.
        self._doing = "looking"

    @property
    def sure(self):
        """Has it seen the ball often enough, and just now?"""
        return self._sightings >= SIGHTINGS

    def look(self, picture, look, guide, lens):
        """Look for the ball in a picture. Gives the box round it, or None if it isn't sure."""
        found = []
        for box in self._finder.find(picture, self._colour):
            where = place(box, look, guide, lens)
            if where is not None:
                found.append((*where, box))
        ball = None
        if self._sightings:
            ball = min((ball for ball in found if self._is_same(ball)),
                       key=lambda ball: abs(ball[0] - self._left), default=None)
            if ball is None:
                self._misses += 1
                if self.sure and self._misses < MISSES:
                    return None
                self._sightings = 0
        if ball is None:
            ball = min(found, key=lambda ball: ball[1], default=None)  # The nearest one.
        if ball is None:
            return None
        self._left, self._gap, box = ball
        self._sightings += 1
        self._misses = 0
        return box if self.sure else None

    def _is_same(self, ball):
        left, gap, _ = ball
        near, far = sorted((gap + 0.1, self._gap + 0.1))  # So that a few cm near the robot don't matter.
        return abs(left - self._left) < SAME_BALL and far < near * SAME_GAP

    def steer(self, heading, sensor, stop_at, now):
        """How to drive now: forward, turn left, and which way to point the camera, or None to leave it.

        heading is which way the robot faces, in degrees left. sensor is what the distance
        sensor sees, in metres or None, and Auto-stop holds the robot at stop_at metres.
        """
        if sensor is not None:
            self._held = sensor < stop_at + (SENSOR_ROOM if self._held else 0)
            self._quiet_since = None
        elif self._held:
            # Something touching the sensor can make it go quiet, so don't believe that at once.
            self._quiet_since = self._quiet_since or now
            self._held = now - self._quiet_since < SENSOR_QUIET
        if self._left is None:
            self._doing = "looking"
            return 0.0, 0.0, None
        aside = self._left - heading
        self._point(aside)
        if not self.sure:
            self._doing, self._there, self._turning = "looking", False, False
            return 0.0, 0.0, self._pan

        self._turning = abs(aside) > (TURNED if self._turning else TURN_FIRST)
        if self._turning:
            self._doing, self._there = "chasing", False
            return 0.0, math.copysign(SPIN, aside), self._pan
        near = stop_at + (ROLLED_AWAY if self._there else 0)
        self._there = self._gap <= max(near, stop_at + CLOSE_BY if self._held else 0)
        if self._there or self._held:
            self._doing = "there" if self._there else "blocked"
            return 0.0, 0.0, self._pan
        self._doing = "chasing"
        part = aside / TURN_FIRST
        # In steps, as every change takes the motors a moment.
        return round(SLOW * (1 - abs(part) / 2), 2), round(STEER * part * 50) / 50, self._pan

    def _point(self, aside):
        """Keep the ball in the picture, or look where it was last seen."""
        if abs(aside) < LOOK_AHEAD:
            self._pan = 0.0
        elif abs(aside) > LOOK_ASIDE and (self._pan is None or abs(aside - self._pan) > LOOK_STEP):
            self._pan = aside

    def says(self, going):
        """What it is doing, for the page."""
        ball = "the {} ball".format(self._colour)
        if not going:
            return "I can see {}.".format(ball) if self.sure else (
                "I can't see {} yet. Put it on the floor in front of me.".format(ball))
        return {
            "looking": "Looking for {}. I'm staying still until I see it.",
            "chasing": "Chasing {}.",
            "there": "There! I'm at {}.",
            "blocked": "Something is between me and {}. I'm waiting.",
        }[self._doing].format(ball)


class BallFinder:
    """Finds round patches of a colour in a picture, with OpenCV."""

    def __init__(self):
        self._cv2 = self._numpy = None

    def _load(self):
        if self._cv2 is None:
            import cv2
            import numpy
            cv2.setNumThreads(2)  # Leave room for the video and the motors.
            self._cv2, self._numpy = cv2, numpy

    def _mask(self, small, colour):
        """Which dots of a small picture have this colour."""
        cv2 = self._cv2
        (first, last), strength, brightness = (COLOURS[colour][key] for key in ("hue", "strength", "brightness"))
        # OpenCV's hues go from 0 to 179, and the other two to 255.
        hues = [(first, last)] if first <= last else [(first, 359), (0, last)]
        painted = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
        mask = None
        for low, high in hues:
            part = cv2.inRange(painted, (low / 2, strength * 2.55, brightness * 2.55), (high / 2, 255, 255))
            mask = part if mask is None else cv2.bitwise_or(mask, part)
        return mask

    def find(self, picture, colour):
        """The box round each one: x, y, width and height, as parts of the picture."""
        self._load()
        cv2, numpy = self._cv2, self._numpy
        small = cv2.resize(numpy.asarray(picture.convert("RGB")), LOOK_SIZE, interpolation=cv2.INTER_AREA)
        mask = self._mask(small, colour)
        found = []
        for edge in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]:
            x, y, width, height = cv2.boundingRect(edge)
            if min(width, height) < SMALLEST - 1 or max(width, height) < SMALLEST:
                continue
            if x == 0 or y == 0 or x + width == LOOK_SIZE[0] or y + height == LOOK_SIZE[1]:
                continue  # Part of it is outside the picture, so its size can't be known.
            if max(width, height) - 1 > LONGEST * min(width, height):
                continue
            # Everything inside the edge counts, so the shine on a ball doesn't make a hole in it.
            filled = cv2.contourArea(edge) + len(edge) / 2 + 1
            if not FILLED[0] <= filled / (width * height) <= FILLED[1]:
                continue
            # A ball stands alone. A patch of a wall has more of the same colour round it.
            left, top = max(0, x - width // 2), max(0, y - height // 2)
            around = cv2.countNonZero(mask[top:y + height + height // 2, left:x + width + width // 2])
            inside = cv2.countNonZero(mask[y:y + height, x:x + width])
            if around - inside > CROWDED * filled:
                continue
            found.append((x / LOOK_SIZE[0], y / LOOK_SIZE[1], width / LOOK_SIZE[0], height / LOOK_SIZE[1]))
        return found
