"""Drive the pi-top rover from a phone or tablet.

On the Pi:
    python3 -m rover             # Then open the address it prints.
    python3 -m rover --dry-run   # A pretend robot, on any computer.

Everyone on the same Wi-Fi can open the page, so use it at home and do not
forward the port to the internet.
"""

import argparse
import base64
import binascii
import json
import logging
import math
import signal
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .robot import BusyError

PAGE = Path(__file__).resolve().parent / "web" / "index.html"
MAX_BODY = 4096
MAX_PHOTO_BODY = 3_000_000
MAX_TEXT = 200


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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # Keep connections open: much less lag.
    disable_nagle_algorithm = True
    timeout = 60
    rover = None  # Set by make_server().

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)

        def whole(name):
            text = query.get(name, ["0"])[0]
            return int(text) if text.isdecimal() else 0

        if url.path == "/":
            self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/state":
            self.reply_json(200, self.rover.state(whole("trail_id"), whole("from")))
        elif url.path == "/frame":
            camera = self.rover.camera
            picture = camera.frame(whole("after")) if camera else None
            if picture is None:
                self.reply(204, b"", None)
            else:
                self.reply(200, picture[1], camera.content_type, {"X-Frame": str(picture[0])})
        elif url.path == "/faces" and self.rover.greeter:
            self.reply_json(200, {"people": self.rover.greeter.people()})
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

        # Another website open in the same browser must not drive the robot.
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            return self.reply_json(403, {"error": "Wrong origin"})

        answer = {"ok": True}
        try:
            data = json.loads(body or b"{}")
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            if self.path == "/drive":
                self.rover.drive(
                    number(data, "x", 1), number(data, "y", 1),
                    abs(number(data, "speed", 1)),
                    str(data.get("client", ""))[:40], number(data, "seq", 1e12))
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
            elif self.path == "/reset-map":
                self.rover.reset_map()
            elif self.path.startswith("/faces"):
                answer = self.change_faces(data)
                if answer is None:
                    return self.reply_json(404, {"error": "Not found"})
            else:
                return self.reply_json(404, {"error": "Not found"})
        except BusyError as error:
            return self.reply_json(503, {"error": str(error)})
        except ValueError as error:
            return self.reply_json(400, {"error": str(error)})
        except Exception:
            logging.exception("Request to %s failed", self.path)
            return self.reply_json(500, {"error": "That went wrong. The Pi's terminal has the details."})
        self.reply_json(200, answer)

    def change_faces(self, data):
        greeter = self.rover.greeter
        if greeter is None:
            raise ValueError("Recognising faces needs the camera, which isn't working")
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
        if self.path == "/faces/test":
            return greeter.test()
        if self.path == "/faces/watch":
            greeter.watch(data.get("on") is True)
            return {"ok": True}
        return None

    def reply_json(self, status, data):
        self.reply(status, json.dumps(data).encode(), "application/json")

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


def make_server(rover, host, port):
    return Server((host, port), type("RoverHandler", (Handler,), {"rover": rover}))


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

    rover = connect()
    try:
        server = make_server(rover, args.host, args.port)
        rover.start()
        shown = wifi_address() if args.host == "0.0.0.0" else args.host
        print("\nOn your phone or tablet, open:  http://{}:{}\nCtrl+C to finish.\n".format(
            shown, args.port), flush=True)
        for name, problem in rover.state()["problems"].items():
            print("Not working: {} ({})".format(name, problem), flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nFinishing.")
    finally:
        rover.close()

