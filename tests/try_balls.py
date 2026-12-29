"""Tries the ball finder on made-up pictures. This isn't one of the tests, as it needs OpenCV.

    uv run --no-project --python 3.11 --with pillow --with "numpy<2" \
        --with opencv-python-headless==4.6.0.66 python -m tests.try_balls

Run it after changing the finder or the colours in rover/balls.py. It takes about a minute, and
fails if the robot would miss too many balls or believe in ones that aren't there. Each picture is
what the robot's camera would see in a room, drawn through the bend of its lens, then
made dimmer or brighter, tinted, blurred and speckled. Add a folder to keep some pictures there.
"""

import io
import math
import multiprocessing
import sys
from pathlib import Path

from rover.balls import COLOURS, SIGHTINGS, BallChase, BallFinder
from rover.robot import GUIDE, LENS

# Red, green and blue, from 0 to 1, as measured in a photo of the real balls.
BALLS = {"pink": (0.80, 0.26, 0.22), "hot pink": (0.90, 0.25, 0.45), "blue": (0.05, 0.17, 0.42), "green": (0.08, 0.68, 0.38)}
CARPET, BOARDS, NAVY, CREAM = (0.72, 0.66, 0.58), (0.62, 0.43, 0.26), (0.09, 0.14, 0.32), (0.85, 0.82, 0.75)
SKINS = [(0.90, 0.70, 0.60), (0.76, 0.52, 0.40), (0.45, 0.29, 0.21)]
WOODS = [(0.66, 0.42, 0.24), (0.48, 0.25, 0.15), (0.80, 0.62, 0.40)]
BLACKS = [(0.05, 0.05, 0.06), (0.11, 0.11, 0.12)]
LIGHTS = {"bright": 1.15, "ordinary": 0.8, "dim": 0.4, "very dim": 0.22}
TINTS = {"daylight": (0.95, 1.0, 1.08), "white": (1, 1, 1), "lamp": (1.10, 1.0, 0.82)}
WIDTH, HEIGHT = 640, 480
RAYS = None


def rays():
    """Which way each dot of the picture looks: ahead, left and up. Worked out once."""
    global RAYS
    if RAYS is None:
        import cv2
        import numpy as np
        matrix = np.array([[LENS[0], 0, LENS[2]], [0, LENS[1], LENS[3]], [0, 0, 1]])
        across, down = np.meshgrid(np.arange(WIDTH, dtype=float), np.arange(HEIGHT, dtype=float))
        dots = np.stack([across, down], -1).reshape(-1, 1, 2)
        flat = cv2.undistortPointsIter(dots, matrix, np.array(LENS[4:]), None, None, (3, 40, 1e-9)).reshape(HEIGHT, WIDTH, 2)
        nod = np.radians(GUIDE["tilt"])
        RAYS = np.stack([np.cos(nod) + flat[..., 1] * np.sin(nod), -flat[..., 0], np.sin(nod) - flat[..., 1] * np.cos(nod)], -1)
        RAYS = (RAYS / np.linalg.norm(RAYS, axis=-1, keepdims=True)).astype("float32")  # Half as slow.
    return RAYS


def draw(things, floor, wall, wall_at, light, tint, seed, smear=0):
    """A picture. things are balls: ahead and left of the lens, up, radius, colour, and how shiny."""
    import cv2
    import numpy as np
    from PIL import Image
    chance = np.random.default_rng(seed)
    speckle = lambda *size: chance.standard_normal(size, dtype="float32")
    vector = lambda *numbers: np.array(numbers, dtype="float32")
    way = rays()
    eye = vector(0, 0, GUIDE["height"])
    with np.errstate(divide="ignore", invalid="ignore"):
        to_floor = np.where(way[..., 2] < 0, -eye[2] / way[..., 2], np.inf)
        to_wall = np.where(way[..., 0] > 0, wall_at / way[..., 0], np.inf)
    nearest = np.minimum(to_floor, to_wall)
    spot = eye + way * np.minimum(nearest, 50)[..., None]
    rough = cv2.GaussianBlur(speckle(HEIGHT, WIDTH), (0, 0), 1.2) * 0.25
    soft = cv2.resize(speckle(6, 8), (WIDTH, HEIGHT), interpolation=cv2.INTER_CUBIC) * 0.06
    is_floor = to_floor < to_wall
    picture = np.where(is_floor[..., None], vector(*floor), vector(*wall)) * (1 + np.where(is_floor, rough, rough * 0.2) + soft)[..., None]
    sun = vector(-0.35, 0.3, 0.9)
    sun /= np.linalg.norm(sun)
    for ahead, left, up, radius, *_ in things:  # The shadow under each one.
        far = np.hypot(spot[..., 0] - ahead + 0.3 * radius, spot[..., 1] - left + 0.3 * radius)
        picture *= np.where(is_floor, 1 - 0.55 * np.exp(-(far / radius) ** 2 * 1.5) * (up < 2 * radius), 1)[..., None]
    for ahead, left, up, radius, colour, shine in things:
        middle = vector(ahead, left, up) - eye
        along = way @ middle
        beside = middle @ middle - along ** 2
        hit = (beside < radius ** 2) & (along > 0)
        reach = along - np.sqrt(np.maximum(0, radius ** 2 - beside))
        hit &= reach < nearest
        facing = (way * reach[..., None] - middle) / radius
        shade = 0.45 + 0.65 * np.maximum(0, facing @ sun) - 0.15 * np.maximum(0, -facing[..., 2])
        bounce = 2 * (facing @ sun)[..., None] * facing - sun
        glint = shine * np.maximum(0, -(bounce * way).sum(-1)) ** 25
        picture = np.where(hit[..., None], vector(*colour) * shade[..., None] + glint[..., None], picture)
        nearest = np.where(hit, reach, nearest)
    picture = np.clip(picture * light * vector(*tint), 0, 1) * 255
    picture = cv2.GaussianBlur(picture, (0, 0), 0.8)
    if smear:
        picture = cv2.blur(picture, (smear, 1))
    picture += speckle(*picture.shape) * (4 if light > 0.5 else 7)  # Cameras speckle more in the dark.
    image = Image.fromarray(np.clip(picture, 0, 255).astype("uint8"))
    file = io.BytesIO()
    image.save(file, "JPEG", quality=80)
    return Image.open(file).convert("RGB")


def believed(*room):
    """The balls that the robot would be sure of after a few pictures of this room, and where."""
    *things, seed, smear = room
    pictures = [draw(*things, seed * 100 + look, smear) for look in range(SIGHTINGS)]
    sure = {}
    for colour in COLOURS:
        chase = BallChase(colour, FINDER)
        for picture in pictures:
            chase.look(picture, (0.0, 0.0), GUIDE, LENS)
        if chase.sure:
            sure[colour] = chase._left, chase._gap
    return sure


FINDER = BallFinder()


def ball(colour, away, degrees):
    angle = math.radians(degrees)
    return away * math.cos(angle), away * math.sin(angle), 0.02, 0.02, BALLS[colour], 0.35


def find_one(job):
    """There is a ball: is it found, in the right place? And are the other colours not?"""
    kind, away, degrees, floor, wall, light, tint, smear, seed = job
    sure = believed([ball(kind, away, degrees)], floor, wall, 2.4, LIGHTS[light], TINTS[tint], seed, smear)
    where = sure.pop("pink" if "pink" in kind else kind, None)
    # How far matters close up, where it stops. Further off, which way is what counts.
    slack = 0.04 if away <= 0.3 else away * 0.4
    right = where is not None and abs(where[0] - degrees) < 3 and abs(where[1] + 0.07 - away) < slack
    return job, where is not None, right, list(sure)


def find_none(job):
    """There is no ball: does it believe in one?"""
    name, things, floor, wall, wall_at, light, tint, seed = job
    return job, list(believed(things, floor, wall, wall_at, LIGHTS[light], TINTS[tint], seed, 0))


def main():
    import numpy as np
    chance = np.random.default_rng(7)
    pick = lambda options: options[chance.integers(len(options))]
    balls, none = [], []
    for kind in BALLS:
        for away in (0.3, 0.5, 0.8, 1.1, 1.4):
            for light in LIGHTS:
                for wall in (NAVY, CREAM):
                    for tint in TINTS:
                        balls.append((kind, away, float(chance.uniform(-22, 22)), pick([CARPET, BOARDS]), wall,
                                      light, tint, pick([0, 0, 5]), len(balls)))
    for wall_at in (0.6, 1.0, 1.6, 2.4):
        for light in LIGHTS:
            for tint in TINTS:
                for wall in (NAVY, CREAM):
                    for floor in (CARPET, BOARDS):
                        none.append(("an empty room", [], floor, wall, wall_at, light, tint, len(none)))
                    for name, colours in (("skin", SKINS), ("wood", WOODS), ("a dark blue thing", [NAVY]), ("a black thing", BLACKS)):
                        # Round things, on the floor or above it, as toes, knobs and hands may be. Something of
                        # the same colour and size as a ball does look like one, so blue ones are smaller or bigger.
                        sizes = [(0.007, 0.012), (0.033, 0.09)] if colours == [NAVY] else [(0.012, 0.03), (0.03, 0.09)]
                        things = [(float(chance.uniform(0.3, wall_at)), float(chance.uniform(-0.3, 0.3)), float(up), float(size), pick(colours), 0.1)
                                  for size in (chance.uniform(*some) for some in sizes) for up in [pick([size, size, 0.1, 0.25])]]
                        none.append((name, things, pick([CARPET, BOARDS]), wall, wall_at, light, tint, len(none)))
    with multiprocessing.Pool(max(1, multiprocessing.cpu_count() - 2)) as pool:
        found, seen = pool.map(find_one, balls, 4), pool.map(find_none, none, 4)

    def table(title, key, rows, good):
        print("\n" + title)
        for name in dict.fromkeys(key(row) for row in rows):
            these = [row for row in rows if key(row) == name]
            print("  {:<20}{:>4} of {}".format(str(name), sum(map(good, these)), len(these)))

    table("Balls found, by colour:", lambda row: row[0][0], found, lambda row: row[1])
    table("By metres away:", lambda row: row[0][1], found, lambda row: row[1])
    table("By light:", lambda row: row[0][5], found, lambda row: row[1])
    table("By wall:", lambda row: "dark blue" if row[0][4] == NAVY else "cream", found, lambda row: row[1])
    table("Believed in a ball that isn't there:", lambda row: row[0][0], seen, lambda row: bool(row[1]))
    misplaced = [row[0] for row in found if row[1] and not row[2]]
    mixed_up = [(row[0], row[3]) for row in found if row[3]]
    print("\nFound in the wrong place: {}. Taken for another colour as well: {}.".format(len(misplaced), len(mixed_up)))
    for row in misplaced[:5] + mixed_up[:5]:
        print("  ", row)
    for job, colours in seen:
        if colours:
            print("   {} ball seen in: {}".format("/".join(colours), job))
    if len(sys.argv) > 1:
        folder = Path(sys.argv[1])
        folder.mkdir(parents=True, exist_ok=True)
        for kind, away, degrees, floor, wall, light, tint, smear, seed in balls[::23]:
            draw([ball(kind, away, degrees)], floor, wall, 2.4, LIGHTS[light], TINTS[tint], seed * 100, smear).save(
                folder / "ball-{}-{}-{}m-{}.png".format(seed, kind.replace(" ", "-"), away, light.replace(" ", "-")))
        for name, things, floor, wall, wall_at, light, tint, seed in none[::23]:
            draw(things, floor, wall, wall_at, LIGHTS[light], TINTS[tint], seed * 100).save(folder / "none-{}.png".format(seed))
    fair = [row for row in found if row[0][5] != "very dim"]
    share = sum(row[1] for row in fair) / len(fair)
    # One camera can't always tell a small thing close up from a ball further off, if the colour is the same.
    alike = [row for row in seen if row[0][0] == "a dark blue thing"]
    fooled = sum(bool(row[1]) for row in alike)
    wrong = sum(bool(row[1]) for row in seen) - fooled + len(mixed_up)
    print("\nFound {:.0%} of the balls, leaving out very dim light. Fooled by {} of {} things of the same colour, "
          "and by {} others.".format(share, fooled, len(alike), wrong))
    return 0 if share > 0.9 and fooled <= len(alike) * 0.05 and len(misplaced) <= len(found) * 0.03 and not wrong else 1


if __name__ == "__main__":
    sys.exit(main())
