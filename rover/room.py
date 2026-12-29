"""The practice robot's room: what is in it, what gets in the way, and how it looks.

Places are in metres, from where the robot starts: forward, left, and up from the floor.
Everything solid is a box: walls and furniture alike. simulator.py has the robot itself.
"""

import math

FIELD_OF_VIEW = math.radians(60)
WIDTH, HEIGHT = 640, 480
FOCAL = WIDTH / 2 / math.tan(FIELD_OF_VIEW / 2)
NEAREST = 0.03  # metres; anything nearer to the lens than this isn't drawn.

ROBOT_SIZE = 0.09  # metres from the middle of the robot to its edge, as if it were round
ROBOT_HEIGHT = 0.2  # It fits under anything higher than this.
SENSOR_HEIGHT = 0.08
SENSOR_SPREAD = 0.13  # How far to each side the distance sensor sees, for each metre ahead.
SENSOR_RAYS = 11

# Nothing here may be the colour of a ball, or a real robot would chase it. The tests check that.
WALL, HALL, CEILING, SKIRTING = "#d2c8b4", "#b3bdb8", "#dedacf", "#8d8373"
BOARDS, HALL_FLOOR, RUG, RUG_EDGE = ("#b08d66", "#a48159"), "#8f8a80", "#857b92", "#6d647a"
WOOD, DARK_WOOD, SOFA, CUSHION = "#9a7448", "#6b4f33", "#4f7f86", "#5f929a"
BOOKS = ("#c58b2b", "#6f5a86", "#d9cfae", "#4f7f86", "#c8692f", "#7a6a55")


def shade(colour, part):
    """The same colour, darker or lighter."""
    return "#" + "".join("{:02x}".format(min(255, round(int(colour[i:i + 2], 16) * part))) for i in (1, 3, 5))


class Box:
    """Something solid, from its low corner to its high one, with flat marks painted on its sides."""

    # How light each side is. A side is the axis it faces along, and which way.
    LIGHT = {(0, -1): 1.0, (0, 1): 0.94, (1, -1): 0.86, (1, 1): 0.9, (2, -1): 0.6, (2, 1): 1.08}

    def __init__(self, low, high, colour, marks=()):
        self.low, self.high = low, high
        self._sides = {side: [(self._on(side), shade(colour, light))] for side, light in self.LIGHT.items()}
        for side, start, end, paint in marks:
            self._sides[side].append((self._on(side, start, end), paint))

    def _on(self, side, start=None, end=None):
        """The corners of a mark on one side, or of that whole side."""
        axis, way = side
        across = [other for other in range(3) if other != axis]
        start = start or [self.low[other] for other in across]
        end = end or [self.high[other] for other in across]
        corners = []
        for a, b in ((start[0], start[1]), (end[0], start[1]), (end[0], end[1]), (start[0], end[1])):
            corner = [a, b]
            corner.insert(axis, (self.high if way > 0 else self.low)[axis])
            corners.append(tuple(corner))
        return corners

    def draw(self, eye):
        shapes = []
        for (axis, way), paints in self._sides.items():
            if eye.at[axis] < self.low[axis] if way < 0 else eye.at[axis] > self.high[axis]:
                shapes += [eye.shape([corners], colour) for corners, colour in paints]
        return "".join(shapes)

    def hit(self, start, step):
        """How far along a line the box is, in steps, or None if the line misses it.

        Given only two numbers each, it looks from above.
        """
        near, far = 0.0, math.inf
        for at, by, low, high in zip(start, step, self.low, self.high):
            if abs(by) < 1e-9:
                if not low < at < high:
                    return None
                continue
            one, other = (low - at) / by, (high - at) / by
            near, far = max(near, min(one, other)), min(far, max(one, other))
        return near if near < far else None

    def gap(self, x, y):
        """How far a place on the floor is from it, seen from above."""
        return math.hypot(max(self.low[0] - x, 0, x - self.high[0]), max(self.low[1] - y, 0, y - self.high[1]))


class Eye:
    """The camera's lens: where it is, which way it looks, and where things then are in the picture."""

    def __init__(self, x, y, z, left, up):
        """left and up are which way it looks, in radians."""
        self.at = (x, y, z)
        self._turn = math.cos(left), math.sin(left)
        self._nod = math.cos(up), math.sin(up)

    def _from_here(self, point):
        """How far away in front, to the right and down."""
        (cos, sin), (level, tipped) = self._turn, self._nod
        dx, dy, dz = point[0] - self.at[0], point[1] - self.at[1], point[2] - self.at[2]
        ahead = dx * cos + dy * sin
        return ahead * level + dz * tipped, dx * sin - dy * cos, ahead * tipped - dz * level

    def spot(self, point):
        """Pixels across and down, and pixels in a metre there. None if it is behind, or too near."""
        depth, right, down = self._from_here(point)
        if depth <= 0.15:
            return None
        scale = FOCAL / depth
        return WIDTH / 2 + right * scale, HEIGHT / 2 + down * scale, scale

    def shape(self, shapes, colour):
        """Draw flat shapes that share a colour, leaving out whatever is behind the lens."""
        path = []
        for corners in shapes:
            seen = [self._from_here(corner) for corner in corners]
            if min(corner[0] for corner in seen) < NEAREST:
                seen = self._cut(seen)
            if seen:
                path.append("M{}z".format("L".join("{:.1f} {:.1f}".format(
                    WIDTH / 2 + right * FOCAL / depth, HEIGHT / 2 + down * FOCAL / depth)
                    for depth, right, down in seen)))
        return '<path d="{}" fill="{}"/>'.format("".join(path), colour) if path else ""

    def _cut(self, corners):
        kept = []
        for one, other in zip(corners, corners[1:] + corners[:1]):
            if one[0] >= NEAREST:
                kept.append(one)
            if (one[0] >= NEAREST) != (other[0] >= NEAREST):
                part = (NEAREST - one[0]) / (other[0] - one[0])
                kept.append(tuple(a + (b - a) * part for a, b in zip(one, other)))
        return kept


def flat(x, y, end_x, end_y, z=0.0):
    return [(x, y, z), (end_x, y, z), (end_x, end_y, z), (x, end_y, z)]


FRONT, BACK, LEFT, RIGHT = 2.4, -2.0, 1.9, -2.0  # The room's walls,
HALL_END, TOP = 3.2, 2.4  # the far wall of the hall behind the door, and the ceiling.
DOOR = 0.3, 1.1
TOWARDS_BACK, TOWARDS_FRONT, TOWARDS_RIGHT, TOWARDS_LEFT, UPWARDS = (0, -1), (0, 1), (1, -1), (1, 1), (2, 1)


def walls():
    def skirting(side, start, end):
        return side, (start, 0), (end, 0.09), SKIRTING

    def beside_the_door(start, end):
        frame = (end - 0.06, end) if end == DOOR[0] else (start, start + 0.06)
        marks = [skirting(TOWARDS_RIGHT, start, end), skirting(TOWARDS_LEFT, start, end)]
        marks += [(side, (frame[0], 0), (frame[1], 2.0), DARK_WOOD) for side in (TOWARDS_RIGHT, TOWARDS_LEFT)]
        # The side towards the hall has the hall's colour.
        return Box((start, LEFT, 0), (end, LEFT + 0.1, TOP), WALL,
                   [(TOWARDS_LEFT, (start, 0), (end, TOP), HALL)] + marks)

    window = [(TOWARDS_LEFT, (-1.0, 0.8), (0.5, 1.9), "#8a7a63"), (TOWARDS_LEFT, (-0.93, 0.87), (-0.28, 1.83), "#a9cfe0"),
              (TOWARDS_LEFT, (-0.22, 0.87), (0.43, 1.83), "#a9cfe0")]
    picture = [(TOWARDS_BACK, (1.0, 0.65), (1.6, 1.1), DARK_WOOD), (TOWARDS_BACK, (1.04, 0.69), (1.56, 1.06), "#e0c98f"),
               (TOWARDS_BACK, (1.04, 0.69), (1.56, 0.82), "#8b8f4e")]
    hall = [(side, (LEFT + 0.1, 0), (HALL_END, TOP), HALL) for side in (TOWARDS_BACK, TOWARDS_FRONT)]
    return [
        Box((FRONT, RIGHT - 0.1, 0), (FRONT + 0.1, HALL_END + 0.1, TOP), WALL,
            [hall[0], skirting(TOWARDS_BACK, RIGHT, HALL_END), *picture]),
        Box((BACK - 0.1, RIGHT - 0.1, 0), (BACK, HALL_END + 0.1, TOP), WALL,
            [hall[1], skirting(TOWARDS_FRONT, RIGHT, HALL_END)]),
        Box((BACK, RIGHT - 0.1, 0), (FRONT, RIGHT, TOP), WALL, [skirting(TOWARDS_LEFT, BACK, FRONT), *window]),
        Box((BACK, HALL_END, 0), (FRONT, HALL_END + 0.1, TOP), HALL,
            [skirting(TOWARDS_RIGHT, BACK, FRONT), (TOWARDS_RIGHT, (0.4, 0.55), (0.9, 1.0), DARK_WOOD),
             (TOWARDS_RIGHT, (0.44, 0.59), (0.86, 0.96), "#c9b98f"), (TOWARDS_RIGHT, (0.55, 0.59), (0.75, 0.8), "#a8623a")]),
        beside_the_door(BACK, DOOR[0]),
        beside_the_door(DOOR[1], FRONT),
        Box((DOOR[0], LEFT, 2.0), (DOOR[1], LEFT + 0.1, TOP), WALL),
    ]


def furniture():
    books = []
    for shelf in range(4):
        floor, x = 0.06 + shelf * 0.42, 0.94
        books.append((TOWARDS_LEFT, (x, floor), (1.86, floor + 0.38), DARK_WOOD))
        for i in range(12):
            wide, high = 0.045 + 0.02 * (i * 7 % 3), 0.24 + 0.03 * ((i * 5 + shelf) % 4)
            books.append((TOWARDS_LEFT, (x, floor), (x + wide, floor + high), BOOKS[(i * 5 + shelf * 2 + i // 3) % len(BOOKS)]))
            x += wide + 0.006
    table = (-0.75, -1.55), (0.05, -0.95)
    legs = [Box((x, y, 0), (x + 0.05, y + 0.05, 0.36), DARK_WOOD)
            for x in (table[0][0], table[1][0] - 0.05) for y in (table[0][1], table[1][1] - 0.05)]
    doors = [(TOWARDS_BACK, (y, 0.05), (y + 0.43, 0.36), shade(WOOD, 1.12)) for y in (-0.68, -0.215, 0.25)]
    knobs = [(TOWARDS_BACK, (y, 0.2), (y + 0.03, 0.23), DARK_WOOD) for y in (-0.31, -0.015, 0.29)]
    return [
        # In front: a cupboard with a television on it.
        Box((2.0, -0.7, 0), (2.35, 0.7, 0.4), WOOD, doors + knobs),
        Box((2.15, -0.5, 0.4), (2.2, 0.5, 1.0), "#2a2a2c", [(TOWARDS_BACK, (-0.47, 0.44), (0.47, 0.97), "#454b50")]),
        # To the right: a bookcase, and a table that the robot fits under.
        Box((0.9, RIGHT, 0), (1.9, -1.72, 1.75), WOOD, books),
        Box((*table[0], 0.36), (*table[1], 0.4), WOOD), *legs,
        # Behind: a sofa.
        Box((BACK, -0.65, 0), (-1.25, 0.65, 0.3), SOFA,
            [(UPWARDS, (-1.78, -0.62), (-1.28, -0.02), CUSHION), (UPWARDS, (-1.78, 0.02), (-1.28, 0.62), CUSHION),
             (TOWARDS_FRONT, (-0.65, 0), (0.65, 0.05), DARK_WOOD)]),
        Box((BACK, -0.65, 0.3), (-1.8, 0.65, 0.65), shade(SOFA, 1.15),
            [(TOWARDS_FRONT, (-0.005, 0.3), (0.005, 0.65), SOFA)]),
        Box((BACK, -0.83, 0), (-1.25, -0.65, 0.45), shade(SOFA, 0.92)),
        Box((BACK, 0.65, 0), (-1.25, 0.83, 0.45), shade(SOFA, 0.92)),
        # A cardboard box with tape on it, and a plant in a pot.
        Box((-1.75, 1.35, 0), (-1.3, 1.75, 0.35), "#bf9560",
            [(TOWARDS_FRONT, (1.52, 0), (1.58, 0.35), "#d8c08d"), (UPWARDS, (-1.75, 1.52), (-1.3, 1.58), "#d8c08d")]),
        Box((1.95, 1.4, 0), (2.2, 1.65, 0.25), "#a8623a"),
        Plant((1.85, 1.3, 0.25), (2.3, 1.75, 0.9), "#6f9a3e"),
    ]


class Plant(Box):
    """The leaves of one, which fill the box."""

    LEAVES = [(0.5, 0.3, 0.1), (0.25, 0.45, 0.1), (0.75, 0.45, 0.1), (0.35, 0.7, 0.1), (0.68, 0.72, 0.1), (0.5, 0.88, 0.08)]

    def __init__(self, low, high, colour):
        super().__init__(low, high, colour)
        self._colours = [shade(colour, 0.8 + 0.08 * (i % 4)) for i in range(len(self.LEAVES))]

    def draw(self, eye):
        (x, y, z), (end_x, end_y, top) = self.low, self.high
        middle, shapes = ((x + end_x) / 2, (y + end_y) / 2), []
        for (aside, height, size), colour in zip(self.LEAVES, self._colours):
            # As a flat picture that always faces the camera.
            seen = eye.spot((*middle, z + (top - z) * height))
            if seen:
                across, down, scale = seen
                shapes.append('<ellipse cx="{:.1f}" cy="{:.1f}" rx="{:.1f}" ry="{:.1f}" fill="{}"/>'.format(
                    across + (aside - 0.5) * (end_y - y) * scale, down, size * scale, 1.3 * size * scale, colour))
        return "".join(shapes)


def in_order(things, at):
    """Sort things so that each is drawn after whatever it may hide. at is where the lens is.

    Each is its low corner, its high corner, and anything else. If two don't overlap, there is a
    gap between them along the room, across it or upwards, and the one on the lens's side of
    that gap can't be hidden by the other. With the lens in the gap, neither can.
    """
    first = [set() for _ in things]  # For each, which ones must be drawn before it.
    for i, one in enumerate(things):
        for j in range(i):
            other, may_hide, may_be_hidden = things[j], True, True  # Whether one may hide the other, and the reverse.
            for k in range(3):
                if one[1][k] <= other[0][k]:
                    may_hide &= at[k] <= one[1][k]
                    may_be_hidden &= at[k] >= other[0][k]
                elif other[1][k] <= one[0][k]:
                    may_hide &= at[k] >= one[0][k]
                    may_be_hidden &= at[k] <= other[1][k]
            if may_hide and not may_be_hidden:
                first[i].add(j)
            elif may_be_hidden and not may_hide:
                first[j].add(i)

    def away(i):
        return math.dist(at, [(a + b) / 2 for a, b in zip(*things[i][:2])])

    left, ordered = set(range(len(things))), []
    while left:
        ready = [i for i in left if not first[i] & left]
        # If they go round in a circle, as when a ball is inside something, the furthest is first.
        ready = ready or [max(left, key=away)]
        ordered += [things[i] for i in ready]
        left.difference_update(ready)
    return ordered


class Room:
    """The room and everything in it. person and balls say where they are now with place()."""

    def __init__(self, person, balls):
        self.person = person
        self.balls = balls
        self.boxes = walls() + furniture()
        self._in_the_way = [box for box in self.boxes if box.low[2] < ROBOT_HEIGHT]
        self._sensed = [box for box in self.boxes if box.low[2] <= SENSOR_HEIGHT < box.high[2]]
        boards = [], []
        for row in range(20):
            y = RIGHT + row * 0.2
            x, i = BACK - 0.3 * (row % 3), row
            while x < FRONT:
                boards[i % 2].append(flat(max(x, BACK), y, min(x + 0.9, FRONT), min(y + 0.2, LEFT)))
                x, i = x + 0.9, i + 1
        self._floor = [
            ([flat(BACK, LEFT, FRONT, HALL_END)], HALL_FLOOR),
            (boards[0], BOARDS[0]), (boards[1], BOARDS[1]),
            ([flat(0.3, -0.85, 1.75, 0.85)], RUG_EDGE), ([flat(0.36, -0.79, 1.69, 0.79)], RUG),
            ([flat(BACK, RIGHT, FRONT, HALL_END, TOP)], CEILING),
        ]

    def draw(self, eye, others):
        """An SVG picture. others are drawn too: each is its low corner, its high corner and its shapes."""
        things = [(box.low, box.high, box.draw(eye)) for box in self.boxes]
        things = in_order([thing for thing in things + others if thing[2]], eye.at)
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            '<rect width="{w}" height="{h}" fill="{}"/>{}{}</svg>'
        ).format(WALL, "".join(eye.shape(shapes, colour) for shapes, colour in self._floor),
                 "".join(shapes for _, _, shapes in things), w=WIDTH, h=HEIGHT)

    def hides(self, at, point):
        """Is something solid between two places?"""
        step = [there - here for here, there in zip(at, point)]
        return any((box.hit(at, step) or math.inf) < 1 for box in self.boxes)

    def gap(self, x, y):
        """How far a place on the floor is from the nearest thing that a robot can't go through."""
        gaps = [box.gap(x, y) for box in self._in_the_way]
        there = self.person.place()
        if there:
            gaps.append(max(0, math.dist(there, (x, y)) - self.person.SIZE))
        return min(gaps)

    def move(self, x, y, to_x, to_y):
        """Where the robot gets to, or None if something is in the way."""
        gap = self.gap(to_x, to_y)
        # Someone may have walked up to it, and then it can still get away from them.
        return (to_x, to_y) if gap >= ROBOT_SIZE or gap > self.gap(x, y) else None

    def distance(self, x, y, heading):
        """How far the nearest thing is from a sensor there, in metres. Balls are too small to count."""
        nearest = math.inf
        for i in range(SENSOR_RAYS):
            way = heading + math.atan(SENSOR_SPREAD * (2 * i / (SENSOR_RAYS - 1) - 1))
            step = math.cos(way), math.sin(way)
            for box in self._sensed:
                away = box.hit((x, y), step)
                if away is not None and away < nearest:
                    nearest = away
        there = self.person.place()
        if there:
            dx, dy = there[0] - x, there[1] - y
            ahead = dx * math.cos(heading) + dy * math.sin(heading)
            aside = abs(dy * math.cos(heading) - dx * math.sin(heading))
            if ahead > 0 and aside < self.person.SIZE + ahead * SENSOR_SPREAD:
                nearest = min(nearest, max(0, ahead - self.person.SIZE))
        return nearest
