"""Self-driving: what the robot needs in order to drive with nobody steering.

Every self-driving feature shares this: starting and stopping, checking all the time that it
is still safe, and telling the page what is going on. What to look for and which way to go is up
to the feature, called the "job" here. The only one so far is BallChase, in balls.py.

How it goes:
- A page chooses what to look for. That gets a new number. The wheels stay still, but the page
  can outline what the robot sees.
- Go, with that number, sets the robot off. A number works only once.
- Any stop, or anything going wrong, ends it for good. A new one needs a new number and a new
  press of Go, so a request that comes late or twice can't set the robot off again.
"""

import logging
import math
import threading
import time

from .faces import outline
from .robot import DRIVE_TIMEOUT, SLOW, STOPPED, BusyError

log = logging.getLogger("selfdrive")

LOOK_EVERY = 0.1  # Seconds between looks. Each picture is used only once.
OUTLINE_LASTS = 1.0  # Seconds to go on showing an outline when no newer look replaces it.

# Pushing against something that the distance sensor can't see: the wheels are asked to go
# forward, but for this many seconds they turn slower than this, in metres per second.
STUCK_AFTER = 2.5
STUCK_SPEED = 0.01


class Outing:
    """One time of looking for something, and perhaps of driving to it."""

    def __init__(self, number, what, job):
        self.number = number
        self.what = what
        self.job = job
        self.going = False  # Go has been pressed, and nothing has stopped it since.
        self.heard_at = time.monotonic()  # When its page last said that it is still there.
        self.seen_at = -math.inf  # When the newest picture came that has been looked at.
        self.looking = False  # It is busy with a picture now.
        self.problem = None  # What went wrong with the last look.
        self.outline = None  # What to outline on the page, and until when.
        self.says = None
        self.stuck_since = None


class SelfDriving:
    """Lets the robot drive by itself, for as long as that is safe.

    Looking has a thread of its own, as it takes a while. It only ever asks the Rover to drive,
    for a moment at a time. The motor thread calls check() before each command, so the robot stops
    even if looking hangs. All that decides whether it may drive is kept under the Rover's lock.
    """

    def __init__(self, rover, make_job):
        self._rover = rover
        self._lock = rover._lock
        self._make_job = make_job  # Given what to look for. Raises ValueError if it doesn't know that.
        self._number = int(time.time())  # Not one that a page knows from before a restart.
        self._now = None  # The Outing that is on, if any.
        self._ended = None  # The number of the last one that drove, and why it stopped.
        self._busy = threading.Event()  # There is something to look for.
        threading.Thread(target=self._run, name="self-driving", daemon=True).start()

    # --- Called by the web server -------------------------------------------

    def choose(self, what):
        """Begin to look for something, with the wheels still. Gives the number that Go needs."""
        job = self._make_job(what)
        with self._lock:
            self._rover._refuse_asleep()
            if self._rover._turning_off or self._rover._closing:
                raise BusyError("The robot is turning off")
            if self._now and self._now.going:
                raise BusyError("The robot is driving itself. Press Stop first.")
            self._number += 1
            self._now = Outing(self._number, what, job)
            self._busy.set()
            return self._number

    def still_here(self, number):
        """The page that chose is still open. False if that number is over."""
        with self._lock:
            self.check()  # So that a message which comes too late can't save it.
            if self._now is None or self._now.number != number:
                return False
            self._now.heard_at = time.monotonic()
            return True

    def go(self, number):
        """Set off, once. Raises BusyError, with the reason, if it isn't safe."""
        rover = self._rover
        with self._lock:
            rover._refuse_asleep()
            self.check()
            outing = self._now
            if outing is None or outing.number != number:
                raise BusyError("That was stopped, or came too late. Press Go again.")
            if outing.going:
                return  # The same request again.
            problem = self._not_ready() or self._trouble(outing)
            if problem:
                self.end(problem)  # This Go is used up: only a new press may try again.
                raise BusyError(problem + ".")
            outing.going = True
            self._ended = None
            outing.heard_at = time.monotonic()
            rover._hands_off_until = 0.0  # Go is newer than wherever somebody pointed the camera.
        log.info("Driving itself: %s", outing.what)
        if rover.greeter:
            rover.greeter.follow(False)  # Both turn the camera.

    def stop(self):
        with self._lock:
            self.end("Somebody pressed Stop")

    # --- Under the Rover's lock ---------------------------------------------

    def is_going(self, number=None):
        """Is it driving now? Given a number, only that one counts."""
        return self._now is not None and self._now.going and number in (None, self._now.number)

    def end(self, why):
        """Stop, for good. This is always safe to call."""
        outing, self._now = self._now, None
        self._busy.clear()
        if outing is None or not outing.going:
            return
        self._ended = {"number": outing.number, "why": why}
        self._rover._wanted_drive = STOPPED
        self._rover._wake.set()
        log.info("Stopped driving itself: %s", why)

    def check(self):
        """End it if its page has gone, or if it is driving and something is wrong.

        The motor thread calls this many times a second. It must never raise an exception,
        as that would keep the motor thread from stopping the wheels.
        """
        outing = self._now
        if outing is None:
            return
        try:
            if time.monotonic() - outing.heard_at > DRIVE_TIMEOUT:
                problem = "The page that pressed Go was closed, or lost its connection"
            else:
                problem = self._trouble(outing) if outing.going else None
        except Exception:
            log.exception("Could not check that driving is safe")
            problem = "The robot couldn't check that it is safe"
        if problem:
            self.end(problem)

    def _not_ready(self):
        """Why it can't set off just now."""
        rover = self._rover
        if rover._turning_off or rover._closing:
            return "The robot is turning off"
        if rover._is_waking() or rover._must_stop:
            return "The robot isn't ready yet. Try again in a moment"
        if rover._wanted_drive != STOPPED:
            return "Somebody is driving. Let go first"

    def _trouble(self, outing):
        """Why it isn't safe to drive by itself, in plain words, or None if it is."""
        rover, now = self._rover, time.monotonic()
        if not rover.auto_stop:
            return "Auto-stop is off. It must be on"
        sensor = rover.distance
        if sensor is None or sensor.problem or now - sensor.read_at > DRIVE_TIMEOUT:
            return "The distance sensor isn't working, and Auto-stop needs it"
        if rover._drive is None or "drive" in rover._problems or "map" in rover._problems:
            return "The wheels aren't working. See if you can drive it yourself first"
        if rover._wheel_check.fault:
            return "The {} wheel isn't keeping up. Check it first".format(rover._wheel_check.fault)
        if rover._pan_tilt is None or "pan_tilt" in rover._problems:
            return "The camera can't turn, so the robot can't tell which way it is looking"
        if rover.camera is None or rover.camera.problem:
            return "The camera isn't working"
        if outing.problem:
            return "Looking went wrong ({})".format(outing.problem)
        if now - outing.seen_at > DRIVE_TIMEOUT:
            if outing.looking and outing.going:
                return "Looking at a picture took too long"
            return "No new pictures are coming" if outing.going else "The camera isn't ready yet"
        if self._is_stuck(outing, now):
            return "The wheels are stuck, or something is in the way"

    def _is_stuck(self, outing, now):
        applied = self._rover._applied_drive  # None while a command is being given.
        if applied is not None:
            pushing = outing.going and applied[0] > 0 and (self._rover._speed or 0) < STUCK_SPEED
            outing.stuck_since = (outing.stuck_since or now) if pushing else None
        return outing.stuck_since is not None and now - outing.stuck_since > STUCK_AFTER

    def news(self):
        """What the page shows."""
        outing, now = self._now, time.monotonic()
        news = {"number": None, "what": None, "going": False, "says": None, "outline": None,
                "problem": None, "warning": None, "ended": self._ended}
        if outing is None:
            return news
        news.update(number=outing.number, what=outing.what, going=outing.going, says=outing.says)
        if outing.outline and now < outing.outline[1]:
            news["outline"] = outing.outline[0]
        if not outing.going:
            news["problem"] = self._trouble(outing)
            if not news["problem"] and not self._rover.distance.seen:
                news["warning"] = "Auto-stop can't see anything yet. Put a hand in front of the sensor to check it"
        return news

    # --- Looking, and asking to drive ---------------------------------------

    def _run(self):
        newest = 0  # The number of the last picture.
        while True:
            self._busy.wait()
            started = time.monotonic()
            with self._lock:
                outing = self._now
            if outing is not None:
                try:
                    newest = self._look(outing, newest)
                except Exception as error:
                    self._failed(outing, error)
            time.sleep(max(0.02, LOOK_EVERY - (time.monotonic() - started)))

    def _failed(self, outing, error):
        with self._lock:
            first = outing.problem is None
            outing.problem, outing.looking = str(error) or type(error).__name__, False
            outing.outline = outing.says = None
            if self._now is outing:
                self.check()
        if first:
            log.error("Looking went wrong; retrying", exc_info=error)

    def _look(self, outing, newest):
        """Look at the next picture and, if Go has been pressed, drive a little further."""
        rover = self._rover
        taken = rover.camera.picture(newest, DRIVE_TIMEOUT)
        if taken is None:
            return newest  # check() stops the robot if this goes on.
        newest, picture, came_at = taken
        look, looked_at, outing.looking = rover.pointing(), time.monotonic(), True
        box = outing.job.look(picture, look, rover._guide, rover._lens)
        with self._lock:
            outing.looking = False
            if self._now is not outing:
                return newest  # It was stopped in the meantime.
            outing.seen_at, outing.problem = came_at, None
            going, heading = outing.going, math.degrees(rover._turned)
            sensor, stop_at = rover.distance.level if rover.distance else None, rover.auto_stops_at(SLOW)
            outing.outline = box and (outline(looked_at, look, [box], 0 if going else None), came_at + OUTLINE_LASTS)
        if going:
            forward, turn, pan = outing.job.steer(heading, sensor, stop_at, time.monotonic())
            rover.drive_itself(outing.number, forward, turn, came_at)
            if pan is not None:
                rover.look_along(outing.number, pan)
        outing.says = outing.job.says(going)
        return newest
