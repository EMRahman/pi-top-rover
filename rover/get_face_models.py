"""Download the two files that face recognition needs (39 MB).

Run it once, from the project folder: python3 -m rover.get_face_models

They come from OpenCV's own collection, https://github.com/opencv/opencv_zoo,
at a fixed version, and are checked before use. The detector is the 2022 one
on purpose: newer ones don't work with the Pi's OpenCV 4.6.
"""

import hashlib
import sys
import urllib.request

from .faces import DETECTOR, MODELS, RECOGNISER

BASE = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/"
        "c97242ce7f2a554e288b50eabd9f5df957e78801/models/")
FILES = (
    (DETECTOR, "face_detection_yunet/", 345478,
     "50ef07f702a31741ca46a4c0d947773b64143b9362780237bf0d427d6c79bab7"),
    (RECOGNISER, "face_recognition_sface/", 38696353,
     "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
)


def main():
    MODELS.mkdir(parents=True, exist_ok=True)
    for path, folder, size, checksum in FILES:
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == checksum:
            print("Already here:", path.name)
            continue
        print("Downloading", path.name, "({:.1f} MB)".format(size / 1e6), flush=True)
        with urllib.request.urlopen(BASE + folder + path.name, timeout=30) as reply:
            data = reply.read(size + 1)
        if hashlib.sha256(data).hexdigest() != checksum:
            sys.exit("That download isn't the expected file, so it was not saved.")
        path.write_bytes(data)
    print("Face recognition is ready.")


if __name__ == "__main__":
    main()
