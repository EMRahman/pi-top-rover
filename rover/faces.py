"""Recognises people the robot has met, and greets them.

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

    def look(self, image):
        """Face prints of everyone in a camera picture."""
        _, pixels, faces = self._find(image, 640)
        return [self._print(pixels, face) for face in faces[:4]]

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
    """Remembers people, and greets them when the camera sees them."""

    def __init__(self, picture, say, make_engine=FaceEngine, folder=DATA / "faces",
                 every=CHECK_EVERY, again_after=GREET_AGAIN_AFTER):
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
        self._watching = threading.Event()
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
            path = self._folder / (key + ".jpg")
            if path.exists():
                path.unlink()

    # --- Recognising --------------------------------------------------------

    def _use_engine(self, job):
        with self._engine_lock:
            if self._engine is None:
                self._engine = self._make_engine()
            return job(self._engine)

    def _look(self):
        """Who is in front of the camera: [(key or None, how alike), ...]"""
        picture = self._picture()
        if picture is None:
            raise FaceError("There is no camera picture to check")
        prints = self._use_engine(lambda engine: engine.look(picture))
        with self._lock:
            return [self._match(face) for face in prints]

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
        for key, likeness in self._look():
            with self._lock:
                name = self._people[key]["name"] if key in self._people else None
            seen.append({"name": name, "likeness": round(likeness, 2)})
            if name and key not in greeted:
                greeted.add(key)
                self._last_seen[key] = time.monotonic()
                self._greet(key)
        return {"seen": seen, "needed": SAME_PERSON}

    # --- Automatic greeting -------------------------------------------------

    @property
    def watching(self):
        return self._watching.is_set()

    def watch(self, on):
        if on and not self.watching:
            self._last_seen.clear()
            self._watching.set()
        elif not on:
            self._watching.clear()
            self.problem = None

    def _watch(self):
        while True:
            self._watching.wait()
            started = time.monotonic()
            try:
                if self.people():
                    self._greet_new_arrivals()
                self.problem = None
            except Exception as error:
                if self.problem is None:
                    log.exception("Could not check for faces; retrying")
                self.problem = str(error) or type(error).__name__
            time.sleep(max(0.2, self._every - (time.monotonic() - started)))

    def _greet_new_arrivals(self):
        for key, _ in self._look():
            if key is None or not self.watching:
                continue
            now = time.monotonic()
            last = self._last_seen.get(key)
            if last is None or now - last > self._again_after:
                self._greet(key)
            self._last_seen[key] = now
