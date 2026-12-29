"""Recognises people the robot has met, greets them, and turns the camera to follow them.

Photos are turned into lists of numbers ("face prints") on the robot itself.
Only the prints, a small picture of each face, and the greetings are kept, in
the data/faces folder. Nothing is sent to the internet.
"""

import io
import json
import logging
import math
import os
import threading
import time
import uuid
from pathlib import Path

from .storage import save_file

# Everything the robot saves goes here. Git ignores it, to keep people's faces private.
DATA = Path(__file__).resolve().parent.parent / "data"
MODELS = DATA / "models"
DETECTOR = MODELS / "face_detection_yunet_2022mar.onnx"
RECOGNISER = MODELS / "face_recognition_sface_2021dec.onnx"

# How alike two face prints must be, from 0 to 1, to be the same person. 0.363
# is OpenCV's figure for this model. Raise it if the robot mixes people up,
# lower it if it misses people it should know.
SAME_PERSON = 0.363

CHECK_EVERY = 1.0  # Seconds between looks while automatic greeting is on.
GREET_AGAIN_AFTER = 60.0  # Someone must be out of sight this long.

# Following a face. Finding faces is much quicker than recognising them, so that is
# done often, and recognising only now and then.
FOLLOW_EVERY = 0.2  # Seconds between looks while following.
RECOGNISE_EVERY = 2.0  # Seconds before checking that it is still the same person,
UNSURE_EVERY = 0.5  # or between tries when that isn't clear.
GONE_AFTER = 1.5  # Seconds out of sight before the camera goes back to the middle,
CENTRE_TIME = 1.5  # and what that takes. Faces can't be placed on the way.
SAME_PLACE = 12  # degrees; a face this near where one just was is taken to be the same.

# The outlines round faces on the page. The next look replaces them. If it is late, they
# go anyway, this many seconds after the picture that they came from.
OUTLINE_FOLLOWED = 1.5
OUTLINE_GREETED = 2.5
OUTLINE_ASKED = 2.0  # After Who's there?, which looks only once: seconds from its answer.

MAX_PEOPLE = 50
MAX_PHOTOS = 10  # per person
MAX_PIXELS = 25_000_000

log = logging.getLogger("faces")


class FaceError(ValueError):
    """Something the person using the page can put right."""


class FaceEngine:
    """Finds faces and makes face prints, using OpenCV."""

    def __init__(self):
        if not (DETECTOR.exists() and RECOGNISER.exists()):
            raise FaceError("Face recognition isn't set up. On the Pi, run: python3 -m rover.get_face_models")
        import cv2
        import numpy
        self._cv2, self._numpy = cv2, numpy
        cv2.setNumThreads(2)  # Leave room for the video and the motors.
        self._detector = cv2.FaceDetectorYN.create(str(DETECTOR), "", (320, 240), 0.8)
        self._recogniser = cv2.FaceRecognizerSF.create(str(RECOGNISER), "")

    def _find(self, image, longest):
        """Return the picture for OpenCV and its faces, biggest first."""
        image = image.convert("RGB")
        image.thumbnail((longest, longest))
        pixels = self._numpy.asarray(image)[:, :, ::-1].copy()
        self._detector.setInputSize(image.size)
        found = self._detector.detect(pixels)[1]
        faces = [] if found is None else sorted(found, key=lambda f: -f[2] * f[3])
        return image, pixels, faces

    def _print(self, pixels, face):
        aligned = self._recogniser.alignCrop(pixels, face)
        numbers = self._recogniser.feature(aligned).flatten()
        return [float(n) for n in numbers / self._numpy.linalg.norm(numbers)]

    @staticmethod
    def _box(image, face):
        x, y, width, height = (float(n) for n in face[:4])
        return x / image.width, y / image.height, width / image.width, height / image.height

    def look_where(self, image):
        """The face print of everyone in a camera picture, and where each face is.

        That is x, y, width and height, as parts of the picture. Only the four biggest
        faces get a print, as it takes time. The others have None.
        """
        image, pixels, faces = self._find(image, 640)
        return [(self._print(pixels, face) if i < 4 else None, self._box(image, face))
                for i, face in enumerate(faces)]

    def find(self, image):
        """Only where the faces are, not whose. Much quicker, as the picture is made smaller."""
        image, _, faces = self._find(image, 320)
        return [self._box(image, face) for face in faces]

    def learn(self, photo):
        """The face print, and a small picture, of the one person in a photo."""
        from PIL import Image
        try:
            image = Image.open(io.BytesIO(photo))
            if image.width * image.height > MAX_PIXELS:
                raise FaceError("That photo is too large")
            image, pixels, faces = self._find(image, 640)
        except FaceError:
            raise
        except Exception:
            raise FaceError("That file isn't a photo I can read")
        if not faces:
            raise FaceError("I can't find a face in that photo. Try one that is closer and facing the camera")
        if len(faces) > 1 and faces[1][2] * faces[1][3] > faces[0][2] * faces[0][3] / 2:
            raise FaceError("There is more than one person in that photo. Use one with only them in it")
        x, y, width, height = (int(n) for n in faces[0][:4])
        middle_x, middle_y, half = x + width // 2, y + height // 2, int(max(width, height) * 0.7)
        small = image.crop((middle_x - half, middle_y - half, middle_x + half, middle_y + half))
        buffer = io.BytesIO()
        small.resize((160, 160)).save(buffer, format="JPEG", quality=85)
        return self._print(pixels, faces[0]), buffer.getvalue()


def outline(when, look, boxes, followed=None):
    """What the page needs to draw a line round each of these: faces, or a ball.

    "at" is when the picture came, "look" is which way the camera pointed in it, and "boxes"
    has x, y, width and height as parts of the picture, and whether that is the one to follow.
    """
    return {"at": round(when, 3), "look": [round(angle, 2) for angle in look],
            "boxes": [[round(part, 4) for part in box] + [i == followed] for i, box in enumerate(boxes)]}


def valid_people(people):
    if not isinstance(people, dict):
        return False
    for key, person in people.items():
        if not key or "/" in key or "\x00" in key or not isinstance(person, dict):
            return False
        if not isinstance(person.get("name"), str) or not isinstance(person.get("greeting"), str):
            return False
        prints = person.get("prints")
        if not isinstance(prints, list) or not prints:
            return False
        for face in prints:
            if not isinstance(face, list) or not face:
                return False
            if not all(type(n) in (float, int) and math.isfinite(n) for n in face):
                return False
    return True


class Greeter:
    """Remembers people, and greets or follows them when the camera sees them."""

    def __init__(self, picture, say, make_engine=FaceEngine, folder=DATA / "faces",
                 every=CHECK_EVERY, again_after=GREET_AGAIN_AFTER, mount=None):
        self._picture = picture  # Returns the newest camera picture, or None.
        self._say = say
        self._make_engine = make_engine
        self._folder = Path(folder)
        self._every = every
        self._again_after = again_after
        self._engine = None
        self._engine_lock = threading.Lock()  # OpenCV does one job at a time.
        self._lock = threading.Lock()
        self._people = {}
        self._last_seen = {}
        self._mount = mount  # What turns the camera: the Rover.
        self._switching = threading.Lock()  # Held to change a switch, or to turn the camera.
        self._watching = threading.Event()
        self._following = threading.Event()
        self._busy = threading.Event()  # Either of them is on, and the robot is awake.
        self._paused = False  # The robot is asleep.
        self._resumed = False  # It has just woken up.
        self._greet_at = 0.0
        self._target = None  # Who is being followed.
        self._sure = False  # The last close look recognised them.
        self._seen_at = 0.0  # When they were last in sight,
        self._place = (0.0, 0.0)  # and which way.
        self._recognised_at = 0.0  # When faces were last looked at closely.
        self._rest_until = 0.0
        self._last_picture = None
        self._outline_lock = threading.Lock()  # Only ever held for a moment, never during a look.
        self._outlines = None  # What outlines() gives, until when, and which kind of look it was.
        self._outline_turn = 0  # Goes up when they are taken away, to refuse looks from before that.
        self.problem = None
        self.warning = None
        self._can_save = True
        self._load()
        threading.Thread(target=self._watch, name="faces", daemon=True).start()

    # --- People -------------------------------------------------------------

    @property
    def _file(self):
        return self._folder / "people.json"

    def _load(self):
        try:
            people = json.loads(self._file.read_text())
            if valid_people(people):
                self._people = people
                return
        except FileNotFoundError:
            return
        except (ValueError, OverflowError, RecursionError):
            pass
        except OSError:
            self._cannot_save("I couldn't read people.json.")
            return

        try:
            self._file.chmod(0o600)
            # A hard link keeps the same file and cannot replace an earlier copy.
            while True:
                backup = self._folder / ("people-" + uuid.uuid4().hex + ".json")
                try:
                    os.link(self._file, backup)
                    break
                except FileExistsError:
                    continue
            self._file.unlink()
        except OSError:
            self._cannot_save("people.json is damaged and I couldn't move it aside.")
            return
        self.warning = ("people.json was damaged. I kept it as data/faces/{}. "
                        "I don't know anyone yet. You can add people again.").format(backup.name)
        log.warning(self.warning)

    def _cannot_save(self, message):
        self._can_save = False
        self.warning = message + " I can't save people until this is fixed."
        log.warning(self.warning)

    def _store(self, people):
        save_file(self._file, json.dumps(people).encode())
        self._people = people

    def people(self):
        with self._lock:
            return [{"id": key, "name": person["name"], "greeting": person["greeting"],
                     "photos": len(person["prints"])} for key, person in self._people.items()]

    def thumbnail(self, key):
        with self._lock:
            if key not in self._people:
                return None
        path = self._folder / (key + ".jpg")
        return path.read_bytes() if path.exists() else None

    def save(self, key, name, greeting, photo=None):
        """Add someone, or change them if key is known. Returns their key."""
        if not self._can_save:
            raise FaceError(self.warning)
        if not name:
            raise FaceError("Type a name first")
        greeting = greeting or "Hello, {}!".format(name)
        with self._lock:
            person = self._people.get(key) if key else None
            if key and person is None:
                raise FaceError("That person has been removed")
            if person is None and photo is None:
                raise FaceError("Choose a photo first")
            if person is None and len(self._people) >= MAX_PEOPLE:
                raise FaceError("The robot can remember {} people".format(MAX_PEOPLE))
            if photo and person and len(person["prints"]) >= MAX_PHOTOS:
                raise FaceError("{} photos of one person is plenty".format(MAX_PHOTOS))
        learned = self._use_engine(lambda engine: engine.learn(photo)) if photo else None
        with self._lock:
            if key and key not in self._people:
                raise FaceError("That person has been removed")
            key = key or uuid.uuid4().hex
            person = self._people.get(key, {"prints": []})
            prints = person["prints"] + ([learned[0]] if learned else [])
            updated = {"name": name, "greeting": greeting, "prints": prints}
            try:
                if learned and not person["prints"]:
                    save_file(self._folder / (key + ".jpg"), learned[1])
                self._store({**self._people, key: updated})
            except OSError:
                raise FaceError("I couldn't save this person. Try again.")
        return key

    def remove(self, key):
        with self._lock:
            if key not in self._people:
                return
            remaining = self._people.copy()
            del remaining[key]
            try:
                self._store(remaining)
            except OSError:
                raise FaceError("I couldn't remove this person. Try again.")
            self._last_seen.pop(key, None)
            self._take_outlines_away()  # With nobody left to know, it stops looking.
            path = self._folder / (key + ".jpg")
            if path.exists():
                path.unlink()

    # --- Recognising --------------------------------------------------------

    def _use_engine(self, job):
        with self._engine_lock:
            if self._engine is None:
                self._engine = self._make_engine()
            return job(self._engine)

    def _take(self):
        """The newest camera picture, and what _outline() needs to know about it."""
        turn = self._outline_turn
        picture = self._picture()
        if picture is None:
            raise FaceError("There is no camera picture to check")
        return picture, (turn, time.monotonic(), self._mount.pointing() if self._mount else (0.0, 0.0))

    def _look(self, picture):
        """Who is in a picture: [(key or None, how alike), ...], and the boxes round all the faces."""
        seen = self._use_engine(lambda engine: engine.look_where(picture))
        with self._lock:
            return [self._match(face) for face, _ in seen if face is not None], [box for _, box in seen]

    def _direction(self, box):
        x, y, width, height = box
        return self._mount.direction(x + width / 2, y + height / 2)

    def _match(self, face):
        best, likeness = None, 0.0
        for key, person in self._people.items():
            for known in person["prints"]:
                score = sum(a * b for a, b in zip(face, known))
                if score > likeness:
                    best, likeness = key, score
        return (best if likeness >= SAME_PERSON else None), likeness

    def _greet(self, key):
        with self._lock:
            person = self._people.get(key)
        if person:
            self._say(person["greeting"])

    def test(self):
        """Look once and greet whoever is known, however recently they were seen."""
        if not self.people():
            raise FaceError("The robot doesn't know anyone yet. Add someone in Faces")
        seen, greeted = [], set()
        picture, taken = self._take()
        people, boxes = self._look(picture)
        followed = None
        if self.following and self._target:
            theirs = [i for i, (key, _) in enumerate(people) if key == self._target]
            followed = min(theirs, key=lambda i: self._how_far(self._direction(boxes[i])), default=None)
        self._outline("asked", taken, boxes, followed)
        for key, likeness in people:
            with self._lock:
                name = self._people[key]["name"] if key in self._people else None
            seen.append({"name": name, "likeness": round(likeness, 2)})
            if name and key not in greeted:
                greeted.add(key)
                self._last_seen[key] = time.monotonic()
                self._greet(key)
        return {"seen": seen, "needed": SAME_PERSON}

    # --- Outlines round the faces, for the page -------------------------------

    def outlines(self):
        """The faces in the newest look, as outline() gives them, or None. This never waits for a look to finish."""
        with self._outline_lock:
            if self._outlines is None or time.monotonic() > self._outlines[1]:
                return None
            return self._outlines[0]

    def _outline(self, kind, taken, boxes, followed=None):
        """Show the faces found in a picture. kind is "followed", "greeted" or "asked"."""
        turn, when, look = taken
        until = {"followed": when + OUTLINE_FOLLOWED, "greeted": when + OUTLINE_GREETED,
                 "asked": time.monotonic() + OUTLINE_ASKED}[kind]
        shown = outline(when, look, boxes, followed)
        with self._outline_lock:
            if turn == self._outline_turn and not self._paused:
                self._outlines = (shown, until, kind) if boxes else None

    def _take_outlines_away(self, kind=None):
        """Now, and also those of a look that hasn't finished. Given a kind, only that kind."""
        with self._outline_lock:
            if kind is None or self._outlines and self._outlines[2] == kind:
                self._outlines = None
                self._outline_turn += 1

    # --- Automatic greeting and following ------------------------------------

    @property
    def watching(self):
        return self._watching.is_set()

    @property
    def following(self):
        return self._following.is_set()

    @property
    def follow_problem(self):
        """Why nobody can be followed, if something is wrong."""
        if not self._people:
            return "The robot doesn't know anyone yet. Add someone in Faces"
        return self.problem

    def watch(self, on):
        with self._switching:
            if on and not self.watching:
                self._last_seen.clear()
                self._greet_at = 0.0
                self._watching.set()
            elif not on:
                self._watching.clear()
                self.problem = None
                self._take_outlines_away()
            self._wake_or_rest()

    def follow(self, on):
        """Turn the camera to keep someone it knows in view. This never drives the wheels."""
        with self._switching:
            if on and not self.following:
                self._target = None
                self._rest_until = 0.0
                self._following.set()
            elif not on and self.following:
                self._following.clear()
                self.problem = None
                self._take_outlines_away()
                self._mount.stop_following()
            self._wake_or_rest()

    def pause(self, on):
        """Take no pictures while the robot is asleep. The switches stay as they are."""
        with self._switching:
            self._paused, self._resumed = on, not on
            self._take_outlines_away()
            self._wake_or_rest()

    def _wake_or_rest(self):
        if (self.watching or self.following) and not self._paused:
            self._busy.set()
        else:
            self._busy.clear()
            self._last_picture = None

    def _watch(self):
        while True:
            self._busy.wait()
            started = time.monotonic()
            try:
                if not self.people() or self._check(started):
                    self.problem = None
            except Exception as error:
                self._take_outlines_away()
                if self._paused:
                    continue  # The camera went to sleep during the look.
                if self.problem is None:
                    log.exception("Could not check for faces; retrying")
                self.problem = str(error) or type(error).__name__
            self._centre_if_gone()
            spent = time.monotonic() - started
            if self.following and self.problem is None:
                time.sleep(max(0.1, FOLLOW_EVERY - spent))  # Leave time for the video.
            else:
                time.sleep(max(0.2, self._every - spent))

    def _check(self, now):
        """Look once, for greeting and following together. False if there was no need to."""
        follow = self.following and now >= self._rest_until and self._mount.can_follow()
        if not follow:
            self._target = None
            self._take_outlines_away("followed")
        greet = self.watching and (not self.following or now >= self._greet_at)
        if greet:
            self._greet_at = now + self._every
        if not follow:
            if greet:
                picture, taken = self._take()
                people, boxes = self._look(picture)
                self._outline("greeted", taken, boxes)
                self._greet_new_arrivals([key for key, _ in people])
            return greet

        picture, taken = self._take()
        fresh, self._last_picture = picture is not self._last_picture, picture
        if not (fresh or greet):
            return True
        boxes, places, place, closely = ([], [], None, True) if greet else self._find_again(picture, now)
        if closely:
            people, boxes = self._look(picture)
            places = [self._direction(box) for box in boxes]
            self._recognised_at = now
            if greet:
                self._greet_new_arrivals([key for key, _ in people])
            place = self._choose([(key, place) for (key, _), place in zip(people, places)])
        self._outline("followed", taken, boxes, None if place is None else places.index(place))
        if place is not None and fresh:  # Turning twice for one picture would go too far.
            with self._switching:
                if self.following:  # It may have been switched off during the look.
                    self._seen_at, self._place = now, place
                    self._mount.turn_towards(*place)
        return True

    def _find_again(self, picture, now):
        """Find the faces: their boxes, which way each is, which way the person being followed is,
        and whether to look closely to be sure."""
        since = now - self._recognised_at
        if self._target and self._sure and since >= RECOGNISE_EVERY:
            return [], [], None, True
        boxes = self._use_engine(lambda engine: engine.find(picture))
        places = [self._direction(box) for box in boxes]
        if places and self._target and self._sure and now - self._seen_at < UNSURE_EVERY:
            nearest = min(places, key=self._how_far)
            if self._how_far(nearest) < SAME_PLACE:
                return boxes, places, nearest, False
        return boxes, places, None, bool(places) and since >= (UNSURE_EVERY if self._target else CHECK_EVERY)

    def _how_far(self, place):
        return math.hypot(place[0] - self._place[0], place[1] - self._place[1])

    def _choose(self, seen):
        """Stay with the same person. With nobody to follow, take the biggest face it knows."""
        if self._target is None:
            self._target, place = next(((key, place) for key, place in seen if key), (None, None))
        else:
            place = min((place for key, place in seen if key == self._target), key=self._how_far, default=None)
        self._sure = place is not None
        return place

    def _centre_if_gone(self):
        with self._switching:
            now = time.monotonic()
            if self._resumed and not self._paused:  # Nobody could be seen during the sleep.
                self._resumed, self._seen_at = False, now
            if self.following and not self._paused and now - self._seen_at > GONE_AFTER:
                self._target = None
                if self._mount.stop_following():
                    self._rest_until = now + CENTRE_TIME

    def _greet_new_arrivals(self, keys):
        for key in keys:
            if key is None or not self.watching:
                continue
            now = time.monotonic()
            last = self._last_seen.get(key)
            if last is None or now - last > self._again_after:
                self._greet(key)
            self._last_seen[key] = now
