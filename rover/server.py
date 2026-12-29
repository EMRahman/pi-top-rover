"""Drive the pi-top rover from a phone or tablet.

On the Pi:
    python3 -m rover             # Then open the address it prints.
    python3 -m rover --dry-run   # A pretend robot, on any computer.

The page asks for a PIN, which is printed when you start the program in a
terminal. To see it at any time, press "Show it on the robot" on the page, or
run: python3 -m rover.pin
Nothing is encrypted, so use it at home and do not forward the port to the internet.
"""

import argparse
import base64
import binascii
import ipaddress
import json
import logging
import math
import signal
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .faces import DATA
from .pin import Pin, TooManyTries
from .robot import BusyError

PAGE = Path(__file__).resolve().parent / "web" / "index.html"
ICON = Path(__file__).resolve().parent / "web" / "apple-touch-icon.png"
MAX_BODY = 4096
MAX_PHOTO_BODY = 3_000_000
MAX_TEXT = 200
COOKIE = "rover"
REMEMBER = 365 * 24 * 60 * 60  # Seconds before a device must type the PIN again.

# Endings that home networks use and that no website can have.
HOME_NAMES = (".local", ".lan", ".home", ".home.arpa", ".internal")


def number(data, key, limit):
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("{} must be a number".format(key))
    return max(-limit, min(limit, value))


def words(data, key, longest):
    """Text from the page, on one line."""
    value = data.get(key) or ""
    if not isinstance(value, str):
        raise ValueError("{} must be text".format(key))
    return " ".join(value.split())[:longest]


def is_home_address(host):
    """Did the browser ask for the robot itself, not for some website's name?

    A website can point its own name at the robot, and the browser would then
    let that site's page drive it. The name it asked for gives it away.
    """
    try:
        name = (urlsplit("//" + host).hostname or "").rstrip(".")
    except ValueError:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return bool(name) and ("." not in name or name.endswith(HOME_NAMES))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # Keep connections open: much less lag.
    disable_nagle_algorithm = True
    timeout = 60
    rover = None  # These two are set by make_server().
    pin = None

    def refused(self, path):
        """Turn away websites and anyone without the PIN. True if refused."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if not is_home_address(host):
            self.reply_json(403, {"error": "Open the robot by the address it prints when it starts"})
        # Another website open in the same browser must not drive the robot.
        elif origin and urlsplit(origin).netloc != host:
            self.reply_json(403, {"error": "Wrong origin"})
        elif path not in ("/", "/pin") and not self.pin.knows(self.cookie()):
            self.reply_json(401, {"error": "Type the robot's PIN first"})
        else:
            return False
        return True

    def cookie(self):
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                return value
        return ""

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if self.refused(url.path):
            return

        def whole(name):
            text = query.get(name, ["0"])[0]
            return int(text) if text.isdecimal() else 0

        if url.path == "/":
            self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/apple-touch-icon.png":
            self.reply(200, ICON.read_bytes(), "image/png")
        elif url.path == "/state":
            self.rover.used()
            if whole("touched"):  # Someone has touched the page since it last asked.
                self.rover.touched()
            self.reply_json(200, self.rover.state(whole("trail_id"), whole("from"), whole("objects")))
        elif url.path == "/frame":
            camera = self.rover.camera
            picture = camera.frame(whole("after")) if camera else None
            # Which way the camera pointed, and when: the page needs them to put outlines round faces.
            look = "{:.2f},{:.2f},{:.3f}".format(*self.rover.pointing(), time.monotonic())
            if picture is None:
                self.reply(204, b"", None)
            else:
                self.reply(200, picture[1], camera.content_type, {"X-Frame": str(picture[0]), "X-Look": look})
        elif url.path == "/faces":
            greeter = self.rover.greeter
            if not greeter:
                return self.reply_json(503, {"error": "Face recognition couldn't start."})
            answer = {"people": greeter.people()}
            if greeter.warning:
                answer["warning"] = greeter.warning
            self.reply_json(200, answer)
        elif url.path == "/faces/photo" and self.rover.greeter:
            photo = self.rover.greeter.thumbnail(query.get("id", [""])[0])
            if photo is None:
                self.reply_json(404, {"error": "No photo"})
            else:
                self.reply(200, photo, "image/jpeg")
        else:
            self.reply_json(404, {"error": "Not found"})

    def do_POST(self):
        length = self.headers.get("Content-Length", "")
        largest = MAX_PHOTO_BODY if self.path == "/faces" else MAX_BODY
        if not length.isdecimal() or int(length) > largest:
            self.close_connection = True
            return self.reply_json(413, {"error": "Request too large"})
        body = self.rfile.read(int(length))

        if self.refused(self.path):
            return
        # Anyone can send /pin. The other two are sent by the page itself, not by somebody using it.
        if self.path not in ("/pin", "/self-drive/choose", "/self-drive/still-here"):
            self.rover.touched()

        answer, headers = {"ok": True}, None
        try:
            data = json.loads(body or b"{}")
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            if self.path == "/pin" and "show" in data:
                # No PIN is needed: only someone beside the robot can read its screen.
                # The answer never holds it. {"show": false} only asks after the screen.
                if not isinstance(data["show"], bool):
                    raise ValueError("show must be true or false")
                if data["show"]:
                    self.rover.show_pin(self.pin.pin)
                self.rover.check_screen()
            elif self.path == "/pin":
                if not self.pin.check(words(data, "pin", 20)):
                    return self.reply_json(403, {"error": "That isn't the PIN"})
                headers = {"Set-Cookie": "{}={}; Max-Age={}; Path=/; HttpOnly; SameSite=Strict".format(
                    COOKIE, self.pin.cookie, REMEMBER)}
            elif self.path == "/drive":
                client, press = str(data.get("client", ""))[:40], number(data, "press", 1e12)
                if not self.rover.drive(
                        number(data, "x", 1), number(data, "y", 1),
                        abs(number(data, "speed", 1)), client, number(data, "seq", 1e12), press):
                    self.rover.check_awake()
                # The page then tells whoever is driving to let go and press again.
                answer = {"ok": True, "timed_out": self.rover.timed_out(client, press)}
            elif self.path == "/look":
                self.rover.look(number(data, "pan", 180), number(data, "tilt", 180))
            elif self.path == "/say":
                text = words(data, "text", MAX_TEXT)
                if not text:
                    raise ValueError("Type something first")
                self.rover.say(text)
            elif self.path == "/guide":
                self.rover.set_guide(height=number(data, "height", 10), tilt=number(data, "tilt", 90),
                                     width=number(data, "width", 10))
            elif self.path == "/auto-stop":
                if not isinstance(data.get("on"), bool):
                    raise ValueError("on must be true or false")
                self.rover.auto_stop = data["on"]
            elif self.path == "/turn-off":
                self.rover.turn_off()
            elif self.path == "/sleep":
                self.rover.sleep()
            elif self.path == "/wake":
                # The page says which sleep to end, so an old request can't end a newer one.
                self.rover.wake(number(data, "sleep", 1e12))
            elif self.path == "/reset-map":
                self.rover.reset_map()
            elif self.path.startswith("/self-drive/"):
                answer = self.self_drive(data)
                if answer is None:
                    return self.reply_json(404, {"error": "Not found"})
            elif self.path.startswith("/faces"):
                answer = self.change_faces(data)
                if answer is None:
                    return self.reply_json(404, {"error": "Not found"})
            else:
                return self.reply_json(404, {"error": "Not found"})
        except TooManyTries as error:
            return self.reply_json(429, {"error": str(error)})
        except BusyError as error:
            return self.reply_json(503, {"error": str(error)})
        except ValueError as error:
            return self.reply_json(400, {"error": str(error)})
        except Exception:
            logging.exception("Request to %s failed", self.path)
            return self.reply_json(500, {"error": "That went wrong. The Pi's terminal has the details."})
        self.reply_json(200, answer, headers)

    def self_drive(self, data):
        self_driving = self.rover.self_driving
        if self_driving is None:
            raise BusyError("Self-driving couldn't start.")
        if self.path == "/self-drive/choose":
            return {"number": self_driving.choose(words(data, "what", 40))}
        if self.path == "/self-drive/still-here":
            return {"over": not self_driving.still_here(number(data, "number", 1e12))}
        if self.path == "/self-drive/go":
            self_driving.go(number(data, "number", 1e12))
            return {"ok": True}
        if self.path == "/self-drive/stop":
            self_driving.stop()
            return {"ok": True}
        return None

    def change_faces(self, data):
        greeter = self.rover.greeter
        if greeter is None:
            raise ValueError("Face recognition couldn't start.")
        if self.path == "/faces":
            try:
                photo = base64.b64decode(data.get("photo") or "", validate=True)
            except (binascii.Error, TypeError, ValueError):
                raise ValueError("The photo didn't arrive properly")
            key = greeter.save(words(data, "id", 40), words(data, "name", 40),
                               words(data, "greeting", MAX_TEXT), photo or None)
            return {"id": key}
        if self.path == "/faces/remove":
            greeter.remove(words(data, "id", 40))
            return {"ok": True}
        if self.path in ("/faces/test", "/faces/watch", "/faces/follow"):
            self.rover.check_awake()  # These use the camera.
        if self.path == "/faces/test":
            return greeter.test()
        if self.path == "/faces/watch":
            greeter.watch(data.get("on") is True)
            return {"ok": True}
        if self.path == "/faces/follow":
            if data.get("on") is True:
                self.rover.refuse_while_driving_itself()  # Both turn the camera.
            greeter.follow(data.get("on") is True)
            return {"ok": True}
        return None

    def reply_json(self, status, data, headers=None):
        self.reply(status, json.dumps(data).encode(), "application/json", headers)

    def reply(self, status, body, content_type, headers=None):
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # Several requests a second would bury the useful messages.


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        logging.debug("Connection to %s ended early", client_address, exc_info=True)


def make_server(rover, pin, host, port):
    return Server((host, port), type("RoverHandler", (Handler,), {"rover": rover, "pin": pin}))


def wifi_address():
    """This computer's address on the network. Nothing is actually sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return "localhost"


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(
        prog="python3 -m rover",
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="0.0.0.0",
                        help="use 127.0.0.1 to allow only this computer")
    parser.add_argument("--dry-run", action="store_true", help="pretend robot, no hardware")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.dry_run:
        from .simulator import connect
    else:
        from .robot import connect

    # Set this one too: a program started in the background ignores Ctrl+C's
    # signal unless it asks for it.
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, interrupted)

    pin = Pin(DATA / "pin.json")
    # Take the port before touching the hardware: a second copy must stop here,
    # not interfere with the motors of the one that is running.
    try:
        server = make_server(None, pin, args.host, args.port)
    except OSError as error:
        sys.exit("Can't use port {} ({}). Is the robot's program already running?".format(
            args.port, error.strerror))
    rover = connect()
    try:
        server.RequestHandlerClass.rover = rover
        rover.start()
        shown = wifi_address() if args.host == "0.0.0.0" else args.host
        # When this isn't a terminal it is a log, and people share those to get help.
        how = "The PIN is:  " + pin.pin if sys.stdout.isatty() else (
            "To see the PIN, run this on the same computer, in the robot's folder:  python3 -m rover.pin")
        print("\nOn your phone or tablet, open:  http://{}:{}\n{}\nCtrl+C to finish.\n".format(
            shown, args.port, how), flush=True)
        for name, problem in rover.state()["problems"].items():
            print("Not working: {} ({})".format(name, problem), flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nFinishing.")
    finally:
        rover.close()

