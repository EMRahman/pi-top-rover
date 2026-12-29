"""The robot itself: motors, camera, camera mount, voice, screen and battery.

server.py serves the web page; everything that touches hardware is here.
Each part is optional. If one is unplugged the others still work, and the web
page says what is missing.
"""

import io
import json
import logging
import math
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from .face import Face
from .faces import DATA, Greeter
from .storage import save_file
from .wheels import WheelCheck, alike

log = logging.getLogger("rover")

# Check these against the labels where your rover's motors are plugged in.
LEFT_MOTOR_PORT = "M3"
RIGHT_MOTOR_PORT = "M0"

# Check these against the labels where your camera mount's servos are plugged in.
PAN_SERVO_PORT = "S0"
TILT_SERVO_PORT = "S3"

# Where the ultrasonic distance sensor is plugged in: D0 to D7. A1 and A3 also
# work, but only if the expansion plate has firmware 22 or newer.
DISTANCE_PORT = "D3"
DISTANCE_MAX = 2.0  # metres; anything further counts as nothing there

# Auto-stop: don't drive forward when something is this close, in metres. It is
# on whenever the program starts, and can be switched off on the page.
AUTO_STOP_AT = 0.20
REACTION_TIME = 0.5  # Seconds to notice and stop, so brake earlier when faster.

# How far the camera may turn, in degrees either side of straight ahead.
PAN_LIMIT = 70
TILT_LIMIT = 39
SERVO_SPEED = 80  # degrees per second; the servos allow up to 100

# Measured on this robot by watching how far the picture moves:
SERVO_SCALE = 0.87  # The camera turns this much of the angle a servo is given.
# The up/down joint is loose by about 8 degrees, so the camera sits lower after
# coming down than after going up. Always finishing with an upward move puts it
# in the same place each time, which keeps the lines on the floor.
TILT_DIP = 10
TILT_PAUSE = 0.3  # Seconds without a change before doing that.

# Following a face. The mount takes time to move and pictures arrive late, so each
# step is only part of the way: a bigger part is quicker, but may swing about.
FOLLOW_PART = 0.3  # How much of the way to the face to turn in one step.
FOLLOW_STEP = 10  # degrees; the most to turn in one step
FOLLOW_NEAR = 4  # degrees; a face this near the middle is near enough
HANDS_OFF = 4.0  # Seconds to leave the camera alone after a person has turned it.

TURN_SCALE = 0.7  # Below 1 makes turning gentler than driving.
SLOW = 0.2  # The page's Slow, as a part of full speed. Self-driving is never faster.

# The tablet repeats its drive command while a finger is down. If nothing
# arrives for this long (Wi-Fi dropped, browser closed), the motors stop.
DRIVE_TIMEOUT = 0.6
STOP_TIMEOUT = 1.0  # How long to wait for the motors before refusing to turn off.

# To save the battery, the camera and the eyes on the little screen go off when no
# page, greeting or following has used them for this many seconds.
CAMERA_IDLE = 30.0
READ_TIME = 4.0  # Seconds to show typed words on the little screen, at least.
PIN_SHOWN = 60.0  # Seconds the little screen shows the PIN, when the PIN page asks for it.
SPEAK_TIMEOUT = 60.0  # The longest that saying something may take.
HUSH_TIMEOUT = 1.0  # How long to wait, when going to sleep, for the voice to go quiet.

# The robot goes to sleep by itself when nobody has used it for this many seconds, even
# if a page is open. Auto greet and Follow face keep it awake.
SLEEP_AFTER = 120.0
SLEEP_WARNING = 10.0  # The page says so this many seconds before.
SENSOR_START = 3.0  # The longest to keep the wheels still on waking, for the distance sensor.
EYES_ASLEEP = 10.0  # Seconds to show sleeping eyes before pi-top's menu comes back.
# Seconds the eyes have to start in, to show themselves waking up. Shorter than
# CAMERA_IDLE, so that they can't end and start again in that time and show it twice.
EYES_WAKING = 20.0

TICK = 0.05
STOPPED = (0.0, 0.0)
STRAIGHT = (0.0, 0.0)  # Straight ahead, for the camera.
MAX_TRAIL = 4000

# Things the distance sensor has seen, kept on the map as squares of this size.
OBJECT_SIZE = 0.1  # metres
OBJECT_RANGE = 1.5  # Further away than this, where it is would be a guess.
OBJECT_SIGHTINGS = 3  # Ignore anything seen fewer times than this.
MAX_OBJECTS = 400
SENSOR_AHEAD = 0.10  # metres from the wheels to the sensor
# Seconds from the camera seeing something to its picture arriving. This is a guess. If the
# outlines round faces run ahead of the picture when the camera turns, make it bigger.
CAMERA_LATE = 0.15
SWINGS_KEPT = 50  # How many turns of the camera to remember. A fast swipe makes many in that time.
CAMERA_STALE_AFTER = 3.0
CAMERA_RETRY = 5.0
CAMERA_OFF_TIMEOUT = 2.0  # How long to wait, when going to sleep, for the camera to go off.
SENSOR_RETRY = 5.0
BATTERY_CHECK_EVERY = 10.0
BATTERY_CHECK_ASLEEP = 60.0
DISTANCE_CHECK_EVERY = 0.1
GYRO_CHECK_STILL = 0.25  # While driving, it is read every time round instead.
GYRO_GAP = 0.3  # Seconds between two readings; after longer, how it turned in between is a guess.
ROLLS_ON = 0.5  # Seconds after stopping in which the robot may still be moving.

# For drawing the robot's path on the video. The first three can be changed on
# the page (Lines > Adjust), which saves them in guide.json.
GUIDE = {
    "height": 0.10,  # camera lens above the floor, metres
    "tilt": -5.6,    # where the camera points at "straight ahead", degrees up
    "width": 0.20,   # the robot at its widest, metres
}
GUIDE_LIMITS = {"height": (0.03, 0.5), "tilt": (-30, 30), "width": (0.1, 0.5)}
GUIDE_FILE = DATA / "guide.json"

GYRO_FILE = DATA / "gyro.json"  # Which way round the gyroscope is, learned while driving.
GYRO_MOVED = 0.99  # Save that again once it differs by about 8 degrees: this is the cosine.

# The pi-top camera's lens at 640 x 480, as measured by pi-top for their SDK:
# focal lengths, centre, then the five distortion numbers OpenCV uses.
LENS = [480.756, 478.978, 327.488, 242.536, -0.379979, 0.137423, 0.003452, -0.001708, 0.082091]
LENS_SIZE = (640, 480)


def clamp(value, limit):
    return max(-limit, min(limit, value))


class WheelSpeed:
    """Fit a straight line to the last 1.4 seconds of travel, in metres."""

    def __init__(self):
        self.samples = deque(maxlen=40)
        self.direction = 0

    def measure(self, now, left, right, forward):
        # Start afresh on a stop, reversal or turn on the spot. Only the
        # counters tell us how fast the robot actually moves.
        direction = (forward > 0) - (forward < 0)
        if direction != self.direction:
            self.samples.clear()
            self.direction = direction
        if not direction:
            return 0.0

        samples = self.samples
        samples.append((now, (left + right) / 2))
        while now - samples[0][0] > 1.4:
            samples.popleft()
        if now - samples[0][0] < 0.35:
            return 0.0  # At Slow the counter can take a quarter second to move.

        # Use all the readings so a 2 cm step at either end can't swing
        # the answer. The time between reads varies with the work on the bus.
        mean_time = sum(t for t, _ in samples) / len(samples)
        mean_distance = sum(d for _, d in samples) / len(samples)
        slope = sum((t - mean_time) * (d - mean_distance) for t, d in samples)
        return slope / sum((t - mean_time) ** 2 for t, _ in samples)


class Rover:
    """Runs the motors and servos from one thread.

    The web server only records what is wanted; the thread below makes it
    happen. Motor commands take nearly 0.1 s each, so this keeps the page quick
    and means two requests can never talk to the motor board at once.
    """

    def __init__(self, drive=None, pan_tilt=None, camera=None, voice=None,
                 screen=None, battery=None, greeter=None, distance=None, gyro=None,
                 problems=None, simulated=False, lens=LENS, guide_file=GUIDE_FILE,
                 gyro_file=GYRO_FILE):
        self._drive = drive
        self._pan_tilt = pan_tilt
        self.camera = camera
        self.voice = voice
        self.screen = screen
        self.battery = battery
        self.greeter = greeter
        self.distance = distance
        self._lens = lens
        self._guide_file = Path(guide_file)
        self._guide_save = threading.Lock()
        self._guide = self._load_guide()
        self.simulated = simulated
        self.power_off = None  # What turns the Pi off, if anything can.
        self.self_driving = None  # Drives the robot with nobody steering, if anything can: see selfdrive.py.
        self._problems = dict(problems or {})

        self._lock = threading.Lock()
        self._stopped = threading.Condition(self._lock)
        self._wake = threading.Event()
        self._closing = False
        self._turning_off = False
        self._must_stop = False  # Even a new press must wait for a successful stop.
        self._move_failed = False

        self._asleep = False  # Nothing may move, speak or use the camera.
        self._changing = threading.Lock()  # Held while going to sleep or waking up.
        self._sleeps = int(time.time())  # Which sleep this is, so that an old "wake up" can't end it.
        self._touched_at = time.monotonic()  # When somebody last used the robot.
        self._sensor_by = None  # On waking, the wheels wait until then for the distance sensor.
        self._sensor_late = False  # It didn't start in time.
        self._eyes_until = 0.0  # Until when to show the eyes asleep,
        self._waking_until = 0.0  # or waking up.

        self._wanted_drive = STOPPED
        self._drive_deadline = 0.0
        self._pages = {}  # What each open page last sent: see drive().
        self._auto_stop = True
        self._used_at = None  # When a page last asked how things are.
        self._saying = None  # The newest words, whether a greeting, and when.
        self._pin_shown = ("", 0.0)  # The PIN, and until when the little screen shows it.
        self._blocked = False  # Auto-stop is holding the robot back right now.
        self._applied_drive = None  # None: unknown, so send a stop first.

        self._wanted_look = (0.0, 0.0)
        self._applied_look = None
        self._settle_at = None  # When to take up the slack in the tilt joint.
        self._dipped = False
        self._following = False  # Following a face was the last thing to turn the camera.
        self._hands_off_until = 0.0
        self._slack = False  # The tilt joint needs a nod once following ends.
        self._pointing = False  # The mount may be turning right now, so sleep() must wait.
        # When the mount set off, from where, and to where: the last few times, newest last.
        self._swings = ((-math.inf, STRAIGHT, STRAIGHT),)

        self._wheels = None
        self._wheel_speed = WheelSpeed()
        self._speed = None
        self._speed_at = 0.0
        self._gyro_file = Path(gyro_file)
        self._gyro_save = threading.Lock()
        self._saved_up = self._load_up() if gyro else None
        self._wheel_check = WheelCheck(drive.wheel_separation, self._saved_up) if drive else None
        self._gyro = gyro  # Gives how fast the robot is turning: x, y and z, in degrees per second.
        self._gyro_at = 0.0
        self._gyro_failed = False
        self._moved_at = -math.inf  # When the wheels were last asked to move.
        self._turning = None  # When the last turning speed was felt, and that speed, if there was one.
        self._counted = None  # What the counters said last time.
        self._missed_turn = 0.0  # Turning, in radians, that the counters got wrong and the map still needs.
        self._pose = (0.0, 0.0, 0.0)  # metres forward, metres left, radians left
        self._turned = 0.0  # The same radians left, but resetting the map leaves this alone.
        self._trail = [(0.0, 0.0)]
        self._trail_id = int(time.time())  # Not one that a page knows from before a restart.
        self._objects = {}  # Square on the map: [metres forward, metres left, sightings]
        self._objects_id = self._trail_id
        self._quiet_since = None  # When the sensor stopped seeing anything.

        self._thread = threading.Thread(target=self._run, name="rover", daemon=True)

    def start(self):
        self._thread.start()
        threading.Thread(target=self._doze, name="sleep", daemon=True).start()

    def close(self):
        """Have the motor thread stop the wheels before it exits."""
        with self._lock:
            if not self._closing:
                self._closing = True
                self._end_self_driving("The program is ending")
                self._wanted_drive = STOPPED
                self._must_stop = self._drive is not None
                if self._thread.ident is None:
                    self._thread.start()
        self._wake.set()
        self._thread.join()

    # --- Called by the web server -------------------------------------------

    def drive(self, x, y, speed, client="", seq=None, press=None):
        """Drive with x (right) and y (forward) from -1 to 1. False if ignored.

        seq lets a "stop" beat an older "go" that was delayed on the network.
        press goes up by one each time a finger or key goes down. Once a press has
        timed out, a "go" from it is ignored, however late it arrives: only a new
        press sets the robot off again. A stop is always obeyed.

        This is for a person, who always wins: any of these, even one that is ignored, ends self-driving.
        That is so even before Go, as somebody may have pressed it already, and it may still be on its way.
        """
        wanted = (clamp(y, 1) * speed, -clamp(x, 1) * speed * TURN_SCALE)
        with self._lock:
            self._end_self_driving("Somebody used the driving controls")
            if client not in self._pages and len(self._pages) >= 50:
                self._pages.pop(next(iter(self._pages)))
            page = self._pages.setdefault(client, {"seq": -1, "press": -1, "until": 0.0})
            in_time = (seq is None or seq > page["seq"]) and not self._is_over(client, press)
            if self._turning_off or self._must_stop or self._closing or self._asleep or self._is_waking():
                # End even a press that first arrived during the stop, or while asleep.
                if press is not None:
                    page["press"] = max(page["press"], press)
                    page["until"] = 0.0
                in_time = False
            if not in_time and wanted != STOPPED:
                return False
            self._wanted_drive = wanted
            if in_time:
                self._drive_deadline = page["until"] = time.monotonic() + DRIVE_TIMEOUT
                page["press"] = page["press"] if press is None else press
            page["seq"] = page["seq"] if seq is None else max(seq, page["seq"])
        self._wake.set()
        return True

    def _is_over(self, client, press):
        page = self._pages.get(client)
        if page is None or press is None or press > page["press"]:
            return False
        return press < page["press"] or time.monotonic() > page["until"]

    def timed_out(self, client, press):
        """Has this press ended, so the page should ask for a new one?"""
        with self._lock:
            return self._is_over(client, press)

    # --- Self-driving: selfdrive.py decides when, and these do it --------------

    def _drives_itself(self, number=None):
        return self.self_driving is not None and self.self_driving.is_going(number)

    def _end_self_driving(self, why):
        """Under the lock."""
        if self.self_driving is not None:
            self.self_driving.end(why)

    def refuse_while_driving_itself(self):
        with self._lock:
            if self._drives_itself():
                raise BusyError("The robot is driving itself. Press Stop first.")

    @property
    def auto_stop(self):
        return self._auto_stop

    @auto_stop.setter
    def auto_stop(self, on):
        with self._lock:
            self._auto_stop = on
            if not on and self._drives_itself():
                self._end_self_driving("Auto-stop was switched off")

    def drive_itself(self, number, forward, turn, since):
        """Drive for self-driving, as drive() does for a person. False if it may not.

        It never goes backwards, as the sensor only looks ahead, and never faster than Slow. It
        lasts until DRIVE_TIMEOUT after `since`, which is when the picture came that this is based
        on. So without new pictures, or if looking hangs, the wheels stop.
        """
        with self._lock:
            if (not self._drives_itself(number) or not self._auto_stop or self._turning_off or self._must_stop
                    or self._closing or self._asleep or self._is_waking()):
                return False
            self._wanted_drive = (max(0.0, min(SLOW, forward)), clamp(turn, SLOW * TURN_SCALE))
            self._drive_deadline = since + DRIVE_TIMEOUT
        self._wake.set()
        return True

    def look_along(self, number, pan):
        """Turn the camera for self-driving, level. A person's own choice comes first."""
        with self._lock:
            if not self._drives_itself(number) or not self._may_point():
                return
            self._wanted_look = (clamp(pan, PAN_LIMIT), 0.0)
            self._following = False
        self._wake.set()

    # ------------------------------------------------------------------------

    def look(self, pan, tilt):
        """Point the camera, for a person: pan is degrees left, tilt is degrees up."""
        with self._lock:
            self._refuse_asleep()
            self._wanted_look = (clamp(pan, PAN_LIMIT), clamp(tilt, TILT_LIMIT))
            self._following = False
            self._hands_off_until = time.monotonic() + HANDS_OFF
        self._wake.set()

    # --- Called when following a face ---------------------------------------

    def can_follow(self):
        """Is the camera mount working, and has nobody just used it?"""
        with self._lock:
            return self._may_follow()

    def _may_follow(self):
        return self._may_point() and not self._drives_itself()

    def _may_point(self):
        return (self._pan_tilt is not None and "pan_tilt" not in self._problems and not self._asleep
                and time.monotonic() >= self._hands_off_until)

    def direction(self, across, down):
        """Which way a place in the picture is, in degrees left and up of straight ahead.

        across and down go from 0 to 1. How the lens bends things is left out: it only
        matters near the edges, and the next steps put it right.
        """
        fx, fy, middle_x, middle_y = self._lens[:4]
        with self._lock:
            pan, tilt = self._wanted_look
        return (pan - math.degrees(math.atan((across * LENS_SIZE[0] - middle_x) / fx)),
                tilt - math.degrees(math.atan((down * LENS_SIZE[1] - middle_y) / fy)))

    def pointing(self):
        """Which way the camera points in a picture that has just come, in degrees left and up.

        Left also counts how far the whole robot has turned. So the difference between two
        of these is how far things have moved across the picture in between.
        """
        pan, tilt = self._swung_to(time.monotonic() - getattr(self.camera, "late", 0.0))
        return pan + math.degrees(self._turned), tilt

    def _swung_to(self, when):
        """Where the mount had got to. It can't say, so this goes by how fast it turns."""
        # Pictures come late, so that may have been before it last set off.
        swings = self._swings
        began, start, end = next((swing for swing in reversed(swings) if swing[0] <= when), swings[0])
        most = max(0.0, when - began) * SERVO_SPEED * SERVO_SCALE
        return tuple(a + clamp(b - a, most) for a, b in zip(start, end))

    def turn_towards(self, pan, tilt):
        """Turn the camera some of the way to a face. A person's own choice comes first."""
        def step(now, there, limit):
            if abs(there - now) < FOLLOW_NEAR:
                return now
            return clamp(now + clamp((there - now) * FOLLOW_PART, FOLLOW_STEP), limit)

        with self._lock:
            if not self._may_follow():
                return
            wanted = (step(self._wanted_look[0], pan, PAN_LIMIT), step(self._wanted_look[1], tilt, TILT_LIMIT))
            if wanted == self._wanted_look:
                return
            self._wanted_look = wanted
            self._following = True
        self._wake.set()

    def stop_following(self):
        """Look straight ahead again, unless a person has pointed the camera since. True if it moves."""
        with self._lock:
            if not self._following:
                return False
            self._following = False
            if self._asleep:
                return False
            self._wanted_look = (0.0, 0.0)
        self._wake.set()
        return True

    # ------------------------------------------------------------------------

    def say(self, text, greeting=False):
        with self._lock:
            self._refuse_asleep()
            if self.voice is not None:
                self.voice.put(text)
            self._saying = (text, greeting, time.monotonic())

    def greet(self, text):
        try:
            self.say(text, greeting=True)
        except AsleepError:
            pass  # It was put to sleep just as it recognised someone.

    def show_pin(self, pin):
        """Put the PIN on the little screen for a minute, where only someone beside the robot can read it.

        Not with say(), which would speak it, and state() would repeat it. This works while
        asleep, and wakes nothing.
        """
        self._pin_shown = (pin, time.monotonic() + PIN_SHOWN)
        log.info("Asked to show the PIN on the robot's screen")

    def check_screen(self):
        """Say so, in plain words, if the little screen can't show anything."""
        if self.screen is None or self.screen.problem:
            raise BusyError("The robot's screen isn't working. To see the PIN, run this on the Pi, "
                            "in the pi-top-rover folder: python3 -m rover.pin")

    def used(self):
        """A page is open and showing."""
        self._used_at = time.monotonic()

    # --- Sleeping -----------------------------------------------------------

    def touched(self):
        """Somebody is using the robot: touching the page, or sending a command."""
        self._touched_at = time.monotonic()

    def _refuse_asleep(self):
        if self._asleep:
            raise AsleepError("The robot is asleep. Press Wake up first.")

    def check_awake(self):
        """Refuse, in plain words, anything that can't be done while asleep."""
        with self._lock:
            self._refuse_asleep()

    def _unused_for(self):
        """Under the lock: for how many seconds has nobody used the robot?"""
        if (self._wanted_drive != STOPPED or not self._wheels_stopped()
                or self.greeter and (self.greeter.watching or self.greeter.following)):
            self.touched()
        return time.monotonic() - self._touched_at

    def _is_waking(self):
        """Under the lock: must the wheels still wait for the distance sensor to start again?"""
        if self._sensor_by is not None:
            late = time.monotonic() >= self._sensor_by
            if late or self.distance is None or self.distance.answered:
                self._sensor_by, self._sensor_late = None, late
        return self._sensor_by is not None

    def _doze(self):
        """Go to sleep once nobody has used the robot for a while."""
        while not self._closing:
            time.sleep(0.2)
            try:
                self.sleep(by_itself=True)
            except BusyError:
                pass  # It is turning off.

    def sleep(self, by_itself=False):
        """Stop the wheels, then turn the camera, the distance sensor and the eyes off."""
        with self._changing:
            with self._lock:
                if self._asleep or by_itself and self._unused_for() < SLEEP_AFTER:
                    return
                if self._turning_off or self._closing:
                    raise BusyError("The robot is turning off")
                # Eyes that are off already, because no page is open, stay off.
                self._eyes_until = time.monotonic() + EYES_ASLEEP if self._eyes() else 0.0
                self._waking_until = 0.0
                self._asleep = True
                self._sleeps += 1
                self._end_presses("The robot went to sleep")
            try:
                self._wait_until(self._wheels_stopped,
                                 "I can't tell if the wheels have stopped. The robot is staying awake.")
                self._wait_until(lambda: not self._pointing,
                                 "I can't tell if the camera mount has stopped. The robot is staying awake.")
            except BusyError:
                with self._lock:
                    self._asleep = False
                raise
            if self.greeter:
                self.greeter.pause(True)
            if self.distance:
                self.distance.rest()
            if self.battery:
                self.battery.rest(BATTERY_CHECK_ASLEEP)
            if self.voice:
                self.voice.hush()
            if self.camera:
                self.camera.rest()
        log.info("Asleep")

    def wake(self, which):
        """Wake up from sleep number `which`, as given by state()."""
        with self._changing:
            with self._lock:
                if not self._asleep:
                    return
                if self._turning_off or self._closing:
                    raise BusyError("The robot is turning off")
                if which != self._sleeps:
                    raise BusyError("The robot has gone back to sleep. Press Wake up again.")
                now = time.monotonic()
                # Every press from before now has been ended, so a finger that is still
                # down must lift and press again.
                self._sensor_by, self._sensor_late = now + SENSOR_START if self.distance else None, False
                if self._applied_look is not None:
                    self._wanted_look = self._applied_look  # Stay where the camera was left.
                self._waking_until = now + EYES_WAKING
                self._touched_at = now
                self._asleep = False
            for part in (self.distance, self.battery, self.camera):
                if part:
                    part.resume()
            if self.greeter:
                self.greeter.pause(False)
        log.info("Awake")

    # ------------------------------------------------------------------------

    def expression(self):
        """What the little screen should show now. None: leave it to pi-top's menu."""
        pin, until = self._pin_shown
        if time.monotonic() < until and not self._closing:
            # Before anything else, so that it can be read while asleep too.
            return {"mood": "normal", "text": "PIN: " + pin, "gaze": [0, 0]}
        return self._eyes()

    def _eyes(self):
        """expression(), when there is no PIN to show."""
        now = time.monotonic()
        pan, tilt = self._wanted_look
        # The screen is read from behind the robot, so its left is the robot's left.
        gaze = [round(-pan / PAN_LIMIT, 2), round(tilt / TILT_LIMIT, 2)]
        if self._asleep and not self._closing:
            return {"mood": "asleep", "text": None, "gaze": gaze} if now < self._eyes_until else None
        in_use = self._used_at is not None and now - self._used_at < CAMERA_IDLE
        if self._closing or not (in_use or self.greeter and (self.greeter.watching or self.greeter.following)):
            return None
        mood, words = "surprised" if self._blocked else "normal", None
        if self._saying:
            text, greeting, when = self._saying
            if now - when < READ_TIME or self.voice and self.voice.current == text:
                if greeting:
                    mood = "happy"
                else:
                    words = text
        look = {"mood": mood, "text": words, "gaze": gaze}
        # The eyes open slowly, once they have started. They do it only once.
        return dict(look, waking=True) if now < self._waking_until else look

    def turn_off(self):
        """Stop driving, then turn the whole pi-top off."""
        if self.power_off is None:
            raise BusyError("The robot can't turn itself off")
        with self._lock:
            if self._turning_off or self._closing:
                raise BusyError("The robot is already turning off")
            self._turning_off = True
            self._end_presses("The robot is turning off")
        try:
            self._wait_until(self._wheels_stopped, "I can't tell if the wheels have stopped. The robot is staying on.")
            self.power_off()
        except Exception:
            self._power_off_failed()
            raise

    def _power_off_failed(self):
        with self._lock:
            self._turning_off = False

    def _wait_until(self, stopped, problem):
        """Wait for the motor thread to say that something has stopped."""
        self._wake.set()
        with self._stopped:
            # wait_for releases the lock so the motor thread can finish the stop.
            if not self._stopped.wait_for(stopped, STOP_TIMEOUT):
                raise BusyError(problem)

    def _wheels_stopped(self):
        return self._drive is None or (self._applied_drive == STOPPED and not self._must_stop)

    def _end_presses(self, why):
        """Under the lock, finish every held press and any self-driving, and insist on a stop."""
        self._end_self_driving(why)
        self._wanted_drive = STOPPED
        self._must_stop = not self._wheels_stopped()
        for page in self._pages.values():
            page["until"] = 0.0

    def reset_map(self):
        with self._lock:
            self._pose = (0.0, 0.0, 0.0)
            self._trail = [(0.0, 0.0)]
            self._trail_id += 1
            self._objects = {}
            self._objects_id += 1

    def _load_guide(self):
        try:
            saved = json.loads(self._guide_file.read_text())
            return {key: float(saved[key]) for key in GUIDE}
        except FileNotFoundError:
            pass
        except (KeyError, TypeError, ValueError):
            log.warning("Ignoring %s, which is damaged", self._guide_file)
        return dict(GUIDE)

    def set_guide(self, **changes):
        """Match the lines on the video to this robot."""
        guide = {}
        for key, (low, high) in GUIDE_LIMITS.items():
            guide[key] = max(low, min(high, changes[key]))
        with self._lock:
            self._guide = guide
        with self._guide_save:
            # Another request may have overtaken this one while we waited.
            with self._lock:
                if self._guide is not guide:
                    return
            try:
                save_file(self._guide_file, json.dumps(guide).encode())
            except OSError:
                log.exception("Could not save the lines")
                raise BusyError("I couldn't save the lines. Try adjusting them again.")

    def _load_up(self):
        """Which way is up for the gyroscope, if an earlier start learned it."""
        try:
            up = [float(part) for part in json.loads(self._gyro_file.read_text())["up"]]
            if len(up) == 3 and 0.9 < math.hypot(*up) < 1.1:
                return up
        except FileNotFoundError:
            return None
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            pass
        log.warning("Ignoring %s, which is damaged. Turning on the spot makes a new one", self._gyro_file)
        return None

    def _save_up(self):
        with self._gyro_save:
            try:
                save_file(self._gyro_file, json.dumps({"up": self._wheel_check.up}).encode())
            except OSError:
                log.exception("Could not save which way round the gyroscope is")

    def _slip_check(self):
        """Can it notice a slipping wheel? "ready", or what is missing."""
        if self._wheel_check is None:
            return None
        if self._gyro is None:
            return "none"
        return "failed" if self._gyro_failed else self._wheel_check.needs or "ready"

    def state(self, trail_id=0, trail_from=0, objects_id=0):
        with self._lock:
            problems = dict(self._problems)
            waking = self._is_waking()
            unused = 0.0 if self._asleep or waking or self._turning_off else self._unused_for()
            start = trail_from if trail_id == self._trail_id else 0
            speed = self._speed
            if "drive" in problems or "map" in problems or time.monotonic() - self._speed_at > DRIVE_TIMEOUT:
                speed = None
            result = {
                "speed": speed,
                "bad_wheel": self._wheel_check.fault if self._wheel_check else None,
                "slip_check": self._slip_check(),
                "pose": [round(value, 3) for value in self._pose],
                "look": list(self._wanted_look),
                "limits": [PAN_LIMIT, TILT_LIMIT],
                "trail_id": self._trail_id,
                "trail_from": start,
                "trail": self._trail[start:],
                "objects_id": self._objects_id,
                "objects": None if objects_id == self._objects_id else [
                    [round(x, 2), round(y, 2)] for x, y, seen in self._objects.values()
                    if seen >= OBJECT_SIGHTINGS],
                "speaking": self.voice.current if self.voice else None,
                "battery": self.battery.level if self.battery else None,
                "distance": self.distance.level if self.distance else None,
                "distance_seen": bool(
                    self.distance and (getattr(self.distance, "seen", False) or self.distance.level is not None)),
                "distance_port": DISTANCE_PORT,
                "auto_stop": self.auto_stop,
                "blocked": self._blocked,
                "turning_off": self._turning_off,
                "sleep": "asleep" if self._asleep else "waking" if waking else "awake",
                "sleep_number": self._sleeps,
                "sleepy": unused > SLEEP_AFTER - SLEEP_WARNING,  # It will go to sleep soon.
                "guide": dict(self._guide, lens=self._lens, turn=self._turn_radius()),
                "greeting": bool(self.greeter and self.greeter.watching),
                "following": bool(self.greeter and self.greeter.following),
                "self_driving": self.self_driving.news() if self.self_driving else None,
                "faces": self.greeter.outlines() if self.greeter and not self._asleep else None,
                "face_warning": self.greeter.warning if self.greeter else None,
                "waking": bool(self.camera and self.camera.waking),
                "problems": problems,
                "simulated": self.simulated,
            }
        for name in ("camera", "voice", "screen", "battery", "distance"):
            part = getattr(self, name)
            problem = getattr(part, "problem", None)
            if problem:
                problems[name] = problem
        if self._sensor_late and self.distance and not self.distance.answered:
            problems["distance"] = "it didn't start again"
        if self.greeter and self.greeter.problem:
            problems["faces"] = self.greeter.problem
        if self.greeter and self.greeter.following:
            problem = self.greeter.follow_problem
            if "pan_tilt" in problems:
                problem = "The camera can't turn ({})".format(problems["pan_tilt"])
            if problem:
                problems["follow"] = problem
        return result

    def _turn_radius(self):
        """Radius, in metres, of the curve driven with the stick at 45 degrees."""
        separation = self._drive.wheel_separation if self._drive else 0.163
        return round(separation / 2 / TURN_SCALE, 4)

    # --- The hardware thread ------------------------------------------------

    def _run(self):
        while True:
            self._wake.wait(TICK)
            self._wake.clear()
            self._step("drive", self._apply_drive)
            with self._lock:
                if self._closing:
                    if self._wheels_stopped():
                        return
                    continue
            self._step("pan_tilt", self._apply_look)
            self._step("map", self._track)

    def _step(self, name, action):
        """Run one job. A loose cable must never end the loop: it retries."""
        try:
            action()
        except Exception as error:
            message = str(error) or type(error).__name__
            with self._lock:
                first = name not in self._problems
                self._problems[name] = message
                if name in ("drive", "map"):
                    self._wheel_speed.samples.clear()
                    self._speed = None
            if first:
                log.exception("%s failed; retrying", name)
        else:
            with self._lock:
                if name == "drive" and self._move_failed:
                    return  # Keep the warning until a new press actually moves the wheels.
                if name in self._problems and self._has(name):
                    del self._problems[name]

    def _has(self, name):
        return (self._pan_tilt if name == "pan_tilt" else self._drive) is not None

    def _apply_drive(self):
        with self._lock:
            if self.self_driving is not None:
                self.self_driving.check()  # This may end it, and then the wheels stop below.
        if self._drive is None:
            return
        with self._lock:
            if time.monotonic() > self._drive_deadline:
                self._wanted_drive = STOPPED
            wanted = self._hold_back(self._wanted_drive)
            if self._must_stop or self._applied_drive is None or self._asleep:
                wanted = STOPPED
            if wanted == self._applied_drive and not self._must_stop:
                return
            # A move in progress must never count as a confirmed stop.
            self._applied_drive = None
        try:
            if wanted == STOPPED:
                self._drive.stop()
            else:
                forward, turn = wanted
                self._drive.robot_move(
                    forward * self._drive.max_motor_speed,
                    turn * self._drive.max_robot_angular_speed,
                )
        except Exception:
            with self._lock:
                if wanted != STOPPED:
                    self._move_failed = True
                self._end_presses("The wheels had a problem")
            raise
        with self._stopped:
            self._applied_drive = wanted
            if wanted == STOPPED:
                self._must_stop = False
                self._stopped.notify_all()
            else:
                self._move_failed = False

    def _hold_back(self, wanted):
        """Auto-stop: take out the forward part if something is too close.

        Turning and reversing always work, so the robot can get away again.
        """
        forward, turn = wanted
        if not self.auto_stop or self.distance is None or forward <= 0:
            self._blocked = False
            return wanted
        distance = self.distance.level
        limit = self.auto_stops_at(forward)
        if distance is not None:
            # Once stopped, need a bit more room, or it would start and stop.
            self._blocked = distance < limit + (0.05 if self._blocked else 0)
        # With no reading, stay as we were: something touching the sensor can
        # make it go quiet. Letting go of the stick clears this.
        return (0.0, turn) if self._blocked else wanted

    def auto_stops_at(self, forward):
        """How near something may be, in metres, when driving forward at this part of full speed."""
        return AUTO_STOP_AT + forward * (self._drive.max_motor_speed if self._drive else 0) * REACTION_TIME

    def _apply_look(self):
        if self._pan_tilt is None:
            return
        with self._lock:
            # Checked and claimed together, so that nothing can turn once sleep() is done.
            if self._asleep:
                return
            self._pointing = True
            wanted, following = self._wanted_look, self._following
        try:
            self._turn_mount(wanted, following)
        finally:
            with self._stopped:
                self._pointing = False
                self._stopped.notify_all()

    def _turn_mount(self, wanted, following):
        now = time.monotonic()
        pan, tilt = wanted
        if following:
            # Nodding after every step would shake the picture. Do it once, afterwards.
            if wanted != self._applied_look or self._settle_at is not None:
                self._slack = True
                self._point(pan, tilt)
                self._applied_look, self._settle_at = wanted, None
        elif wanted != self._applied_look or self._slack:
            before = self._applied_look
            self._point(pan, tilt)
            if before is None or tilt < before[1] or self._settle_at is not None or self._slack:
                self._settle_at, self._dipped = now + TILT_PAUSE, False
            self._applied_look, self._slack = wanted, False
        elif self._settle_at is not None and now >= self._settle_at:
            if self._dipped:
                self._point(pan, tilt)
                self._settle_at = None
            else:
                self._point(pan, max(-TILT_LIMIT, tilt - TILT_DIP))
                self._settle_at, self._dipped = now + TILT_DIP / SERVO_SPEED + 0.2, True

    def _point(self, pan, tilt):
        # On the pi-top mount, positive pan is left and negative tilt is up.
        for servo, angle in ((self._pan_tilt.pan_servo, pan),
                             (self._pan_tilt.tilt_servo, -tilt)):
            low, high = servo.angle_range
            servo.target_speed = SERVO_SPEED
            servo.target_angle = max(low, min(high, angle / SERVO_SCALE))
        now = time.monotonic()
        # A new tuple each time, as other threads may be reading the old one.
        self._swings = self._swings[1 - SWINGS_KEPT:] + ((now, self._swung_to(now), (pan, tilt)),)

    def _track(self):
        """Estimate where the robot is.

        The counters say how far it went. The gyroscope says how far it turned, if there is
        one and the wheel check has got to know it; otherwise the counters say that too.
        """
        if self._drive is None:
            return
        left = self._drive.left_motor.distance
        right = self._drive.right_motor.distance
        now = time.monotonic()
        forward = self._applied_drive[0] if self._applied_drive else 0
        speed = self._wheel_speed.measure(now, left, right, forward)
        with self._lock:
            self._speed, self._speed_at = speed, now
        wanted = self._wheel_speeds()
        if wanted != STOPPED:
            self._moved_at = now
        moving = now - self._moved_at <= ROLLS_ON
        spin = self._read_gyro(now, moving)
        self._check_wheels(now, wanted, left, right, spin)
        felt = self._felt_turn(now, spin, moving)
        if self._wheels is None:
            self._wheels = self._counted = (left, right)
            return
        if felt is not None:
            counted = (right - self._counted[1]) - (left - self._counted[0])
            self._missed_turn += felt - counted / self._drive.wheel_separation
        self._counted = (left, right)
        # The counters move in 2 cm steps, so ease towards each new reading.
        old_left, old_right = self._wheels
        d_left = (left - old_left) * 0.35
        d_right = (right - old_right) * 0.35
        self._wheels = (old_left + d_left, old_right + d_right)
        # Ease this in as well, so that the turns and the distance stay in step.
        missed = self._missed_turn * 0.35
        self._missed_turn -= missed

        with self._lock:
            x, y, heading = self._pose
            turned = (d_right - d_left) / self._drive.wheel_separation + missed
            moved = (d_left + d_right) / 2
            x += moved * math.cos(heading + turned / 2)
            y += moved * math.sin(heading + turned / 2)
            self._pose = (x, y, heading + turned)
            self._turned += turned
            if math.hypot(x - self._trail[-1][0], y - self._trail[-1][1]) > 0.03:
                self._trail.append((round(x, 3), round(y, 3)))
                if len(self._trail) > MAX_TRAIL:
                    self._trail = self._trail[::2]
                    self._trail_id += 1
            if abs(turned) < 0.05:  # The sensor lags too much in a fast turn.
                self._map_objects()

    def _felt_turn(self, now, spin, moving):
        """How far the robot turned since the last time round, going by the gyroscope, or None."""
        before = self._turning
        if not moving:
            # Add nothing up, or its small errors would slowly turn the map.
            self._turning = (now, 0.0)
            return None
        speed = self._wheel_check.turning(spin)
        self._turning = None if speed is None else (now, speed)
        if speed is None or before is None or now - before[0] > GYRO_GAP:
            return None
        return (before[1] + speed) / 2 * (now - before[0])

    def _check_wheels(self, now, wanted, left, right, spin):
        """Is one wheel turning less than the other, or slipping?"""
        before = self._wheel_check.fault
        self._wheel_check.update(now, wanted, left, right, spin)
        fault = self._wheel_check.fault
        if fault and fault != before:
            log.warning("The %s wheel isn't keeping up. Check it for a loose bolt or something stuck", fault)
        elif before and not fault:
            log.info("No longer warning about the %s wheel", before)
        up = self._wheel_check.up
        if up and (self._saved_up is None or alike(up, self._saved_up) < GYRO_MOVED):
            self._saved_up = up
            # Not in this thread: a slow memory card must never hold up a stop.
            threading.Thread(target=self._save_up, name="save gyroscope", daemon=True).start()

    def _wheel_speeds(self):
        """The speeds asked of the left and right wheel, worked out as pi-top's library does."""
        forward, turn = self._applied_drive or STOPPED
        most = self._drive.max_motor_speed
        ahead = forward * most
        aside = turn * self._drive.max_robot_angular_speed * self._drive.wheel_separation / 2
        left, right = ahead - aside, ahead + aside
        shrink = max(1, abs(left) / most, abs(right) / most)
        return left / shrink, right / shrink

    def _read_gyro(self, now, moving):
        if self._gyro is None or self._asleep or not moving and now - self._gyro_at < GYRO_CHECK_STILL:
            return None
        self._gyro_at = now
        try:
            spin = self._gyro()
        except Exception:
            # The map can do without it, and driving never needs it, so carry on.
            if not self._gyro_failed:
                log.exception("Could not read the gyroscope; retrying")
            self._gyro_failed = True
            return None
        self._gyro_failed = False
        return spin

    def _map_objects(self):
        """Mark what the sensor sees on the map, and rub out what has gone."""
        distance = self.distance.level if self.distance else None
        if distance is not None:
            self._quiet_since = None
            clear = distance - 0.15  # Everything nearer than this must be empty.
        elif not self._objects or not getattr(self.distance, "seen", True):
            # After a sleep, the sensor must see something before its silence means anything.
            self._quiet_since = None
            return
        else:
            # Nothing seen. Wait a moment, as one missed echo looks the same.
            now = time.monotonic()
            self._quiet_since = self._quiet_since or now
            if now - self._quiet_since < 1:
                return
            clear = OBJECT_RANGE
        x, y, heading = self._pose
        cos, sin = math.cos(heading), math.sin(heading)
        for key, (there_x, there_y, seen) in list(self._objects.items()):
            ahead = (there_x - x) * cos + (there_y - y) * sin - SENSOR_AHEAD
            aside = abs((there_y - y) * cos - (there_x - x) * sin)
            if 0 < ahead < clear and aside < 0.08:
                del self._objects[key]
                self._objects_id += seen >= OBJECT_SIGHTINGS
        if distance is None or distance > OBJECT_RANGE:
            return
        there_x = x + (SENSOR_AHEAD + distance) * cos
        there_y = y + (SENSOR_AHEAD + distance) * sin
        key = (round(there_x / OBJECT_SIZE), round(there_y / OBJECT_SIZE))
        thing = self._objects.setdefault(key, [there_x, there_y, 0])
        thing[2] += 1
        self._objects_id += thing[2] == OBJECT_SIGHTINGS
        if len(self._objects) > MAX_OBJECTS:
            del self._objects[next(iter(self._objects))]  # The oldest.
            self._objects_id += 1


class CameraFeed:
    """Keeps the newest camera picture, turned into a JPEG only when asked for.

    The camera uses more power than all the other parts, so it is only on while
    someone is asking for pictures. One thread opens and closes it. After rest(), it
    is off whoever asks, until resume().
    """

    content_type = "image/jpeg"
    late = CAMERA_LATE

    def __init__(self, open_camera, idle=CAMERA_IDLE):
        self._open = open_camera  # Given where to put pictures; returns how to close it.
        self._idle = idle
        self._ready = threading.Condition()
        self._wanted_until = 0.0
        self._resting = False
        self._on = False  # Or about to go on.
        self._image = None
        self._number = 0
        self._jpeg = (0, b"")
        self._time = 0.0
        self.problem = None
        threading.Thread(target=self._run, name="camera", daemon=True).start()

    def _wanted(self):
        return time.monotonic() < self._wanted_until

    def _want(self):
        if not self._resting:
            self._wanted_until = time.monotonic() + self._idle
            self._ready.notify_all()

    def rest(self):
        """Go off now, and stay off. Waits until it is off."""
        with self._ready:
            self._resting = True
            self._wanted_until = 0.0
            self._image = None
            self._ready.notify_all()
            if not self._ready.wait_for(lambda: not self._on, CAMERA_OFF_TIMEOUT):
                log.warning("The camera is slow to go off")

    def resume(self):
        """Go on again when someone next asks for a picture."""
        with self._ready:
            self._resting = False

    def _run(self):
        while True:
            with self._ready:
                self._ready.wait_for(self._wanted)
                self._on = True
            try:
                close = self._open(self._store)
            except Exception as error:
                if self.problem is None:
                    log.exception("Could not start the camera; retrying")
                self._forget(str(error) or type(error).__name__)
                time.sleep(CAMERA_RETRY)
                continue
            log.info("Camera on")
            self._time = time.monotonic()
            stuck = False
            while self._wanted() and not stuck:
                with self._ready:
                    self._ready.wait_for(lambda: not self._wanted(), 0.1)
                stuck = time.monotonic() - self._time > CAMERA_STALE_AFTER
            if stuck:
                self._forget("The camera stopped sending pictures. Check its USB cable.", on=True)
                log.error(self.problem)
            try:
                close()
            except Exception:
                log.exception("Could not close the camera")
            self._forget()  # An old picture must never look like a live one.
            log.info("Camera off")

    def _forget(self, problem=None, on=False):
        with self._ready:
            self._on = on
            self._image = None
            self.problem = problem or self.problem
            self._ready.notify_all()

    def _store(self, image):
        with self._ready:
            if self._resting:
                return
            self._image = image
            self._number += 1
            self._time = time.monotonic()
            self.problem = None
            self._ready.notify_all()

    @property
    def waking(self):
        """Has someone asked for a picture that the camera isn't ready to give?"""
        return self._wanted() and self._image is None and self.problem is None

    def latest(self, timeout=5.0):
        """The newest picture, waking the camera if need be. None if it fails or is resting."""
        with self._ready:
            self._want()
            self._ready.wait_for(lambda: self._image is not None or self.problem or self._resting, timeout)
            return self._image

    def picture(self, after, timeout=1.0):
        """Wait for a picture other than number `after`: its number, the picture, and when it came.

        None if none comes.
        """
        with self._ready:
            self._want()
            self._ready.wait_for(lambda: self._resting or self._image is not None and self._number != after, timeout)
            if self._image is None or self._number == after:
                return None
            return self._number, self._image, self._time

    def frame(self, after, timeout=1.0):
        """The same as a JPEG: its number and the JPEG, or None."""
        newest = self.picture(after, timeout)
        if newest is None:
            return None
        number, image, _ = newest
        with self._ready:
            if self._jpeg[0] == number:
                return self._jpeg
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=70)
        with self._ready:
            self._jpeg = (number, buffer.getvalue())
            return self._jpeg


class Output:
    """Does slow jobs, such as speaking, one at a time in the background.

    action is given the text, and an Event that is set if it should stop at once.
    """

    def __init__(self, name, action):
        self._action = action
        self._jobs = queue.Queue(maxsize=5)
        self._changed = threading.Condition()
        self._over = threading.Event()  # Set to end every job asked for so far.
        self.current = None
        self.problem = None
        threading.Thread(target=self._run, name=name, daemon=True).start()

    def put(self, text):
        try:
            self._jobs.put_nowait((text, self._over))
        except queue.Full:
            raise BusyError("The robot still has a few things to say. Try again in a moment.")

    def hush(self):
        """Cut short what is going on, drop what is waiting its turn, and wait until it is quiet."""
        with self._changed:
            self._over.set()
            self._over = threading.Event()
            self._changed.wait_for(lambda: self.current is None, HUSH_TIMEOUT)

    def _run(self):
        while True:
            text, over = self._jobs.get()
            with self._changed:
                if over.is_set():
                    continue
                self.current = text
            try:
                self._action(text, over)
                self.problem = None
            except Exception as error:
                log.exception("Output failed")
                self.problem = str(error) or type(error).__name__
            finally:
                with self._changed:
                    self.current = None
                    self._changed.notify_all()


class Gauge:
    """Reads something regularly. level is None when it can't be read.

    rest() ends the reading and resume() begins it again. If the part itself can be
    switched off, stop and start do that. They may be slow, or never finish, so they
    have a thread of their own and nothing else waits for them.
    """

    def __init__(self, name, read, every, start=None, stop=None):
        self._name = name
        self._read = read
        self._every = every
        self._start = start
        self._stop = stop
        self._lock = threading.Lock()
        self._switching = None  # The newest thread that starts or stops the part.
        self.level = None
        self.seen = False
        self.problem = None
        self.answered = False  # It has been read, or has failed, since it last began.
        self.read_at = -math.inf  # When that last happened. A part that hangs is never read again.
        self._off = False
        self._over = threading.Event()  # Set when this turn at reading has ended.
        self._begin(self._over, every)

    def rest(self, every=None):
        """Stop reading and forget the last reading. Or, given every, only read that often."""
        if every is not None:
            return self._begin(self._new_turn(), every)
        with self._lock:
            self._off = True
            self._over.set()
            self.level, self.seen, self.problem, self.answered = None, False, None, False
        if self._stop:
            self._switch(self._stop)

    def resume(self):
        over = self._new_turn()
        if self._off:
            self._off = False
            self._switch(lambda: self._start_again(over))
        else:
            self._begin(over, self._every)

    def _new_turn(self):
        with self._lock:
            self._over.set()
            self._over = threading.Event()
            return self._over

    def _switch(self, job):
        """Start or stop the part, once whatever came before has finished."""
        before = self._switching

        def run():
            if before:
                before.join()
            try:
                job()
            except Exception:
                log.exception("Could not switch the %s off", self._name)

        self._switching = threading.Thread(target=run, name=self._name, daemon=True)
        self._switching.start()

    def _start_again(self, over):
        while self._start and not over.is_set():
            try:
                self._start()
                break
            except Exception as error:
                self._note(over, None, error)
                over.wait(SENSOR_RETRY)
        self._begin(over, self._every)

    def _begin(self, over, every):
        threading.Thread(target=self._run, args=(over, every), name=self._name, daemon=True).start()

    def _run(self, over, every):
        while not over.is_set():
            try:
                self._note(over, self._read())
            except Exception as error:
                self._note(over, None, error)
            over.wait(every)

    def _note(self, over, level, error=None):
        with self._lock:
            if over.is_set():
                return  # A reading from before a rest must never be used after it.
            if error is not None and self.problem is None:
                log.error("Could not read the %s; retrying", self._name, exc_info=error)
            self.problem = None if error is None else str(error) or type(error).__name__
            self.seen = self.seen or level is not None
            self.level = level
            self.answered = True
            self.read_at = time.monotonic()


def read_battery():
    from pitop.battery import Battery
    # The first two values are charging (0 no, 1 yes, 2 full) and percent.
    charging, percent = Battery.get_full_state()[:2]
    return {"percent": max(0, min(100, int(percent))), "charging": int(charging) != 0}


class DistanceSensor:
    """pi-top's distance sensor, which can be switched off and on again."""

    def __init__(self):
        self._sensor = None
        self.start()

    def start(self):
        if self._sensor is None:
            from pitop import UltrasonicSensor
            # Few readings to average, so it keeps up with a moving robot.
            self._sensor = UltrasonicSensor(DISTANCE_PORT, queue_len=3, max_distance=DISTANCE_MAX)

    def stop(self):
        # On A1 and A3, pi-top's library carries on reading after close(), and a new
        # sensor would do the same as well. So leave those open, and just don't read them.
        if DISTANCE_PORT.startswith("D"):
            # Its pin can't be used again until it is closed, and what it saw goes too.
            sensor, self._sensor = self._sensor, None
            if sensor is not None:
                sensor.close()

    def read(self):
        distance = round(self._sensor.distance, 2)
        # "Nothing there" and "no sensor there" look the same, so neither is
        # ever shown as "all clear".
        return distance if distance < DISTANCE_MAX else None


class BusyError(Exception):
    pass


class AsleepError(BusyError):
    pass


def speak(text, over):
    """Say it aloud. Stops at once if over, an Event, is set."""
    program = shutil.which("espeak-ng") or shutil.which("espeak")
    if program is None:
        raise RuntimeError("To give the robot a voice, run on the Pi: sudo apt install espeak-ng")
    # The text goes in through stdin, so it can never be read as an option.
    with subprocess.Popen([program, "--stdin", "-s", "150"], stdin=subprocess.PIPE,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as child:
        words, end, complaints = text.encode(), time.monotonic() + SPEAK_TIMEOUT, None
        while complaints is None:
            try:
                complaints = child.communicate(words, timeout=0.05)[1]
            except subprocess.TimeoutExpired:
                words = None  # It has them already.
                if over.is_set() or time.monotonic() > end:
                    child.kill()
    if child.returncode and not over.is_set():
        detail = complaints.decode(errors="replace").strip().splitlines()
        raise RuntimeError("Speech failed: " + (detail[-1] if detail else "no details"))


def power_off(on_failure=None):
    command = ["sudo", "-n", "systemctl", "poweroff"]
    # Ask first whether it is allowed, so that the page can be told.
    allowed = subprocess.run(command[:2] + ["-l"] + command[2:], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    if allowed.returncode:
        raise BusyError("This Pi won't let the program turn it off. Use the pi-top's own menu")

    def go():
        log.info("Turning off, as asked on the page")
        try:
            if not subprocess.run(command, stdin=subprocess.DEVNULL, timeout=10).returncode:
                return
        except Exception:
            log.exception("Could not turn off the Pi")
        else:
            log.error("The Pi would not turn off")
        if on_failure is not None:
            on_failure()

    threading.Timer(1.0, go).start()  # Leave time to answer the page.


def connect():
    """Find the real hardware. Missing parts become messages, not crashes."""
    problems = {}

    def attempt(name, build):
        try:
            return build()
        except Exception as error:
            log.exception("Could not start: %s", name)
            problems[name] = str(error) or type(error).__name__
            return None

    def build_drive():
        from pitop import DriveController
        return DriveController(left_motor_port=LEFT_MOTOR_PORT,
                               right_motor_port=RIGHT_MOTOR_PORT)

    def build_pan_tilt():
        from pitop import PanTiltController
        pan_tilt = PanTiltController(servo_pan_port=PAN_SERVO_PORT,
                                     servo_tilt_port=TILT_SERVO_PORT)
        # Use a saved calibration. Without one, calibrate() would stop and wait
        # for typed answers, so leave it alone.
        if (Path.home() / ".config/pi-top/sdk/pan_tilt.conf").exists():
            pan_tilt.calibrate()
        return pan_tilt

    def build_distance():
        sensor = DistanceSensor()
        return Gauge("distance", sensor.read, DISTANCE_CHECK_EVERY, sensor.start, sensor.stop)

    def build_gyro():
        from pitop import IMU
        imu = IMU()

        def read():
            spin = imu.gyroscope
            return spin.x, spin.y, spin.z

        read()  # The first reading switches it on.
        return read

    def open_camera(store):
        from pitop import Camera
        camera = Camera(resolution=(640, 480))
        camera.on_frame = store
        return lambda: camera.__exit__(None, None, None)  # It has no close().

    def build_self_driving():
        from .balls import BallChase, BallFinder
        from .selfdrive import SelfDriving
        finder = BallFinder()
        return SelfDriving(rover, lambda colour: BallChase(colour, finder))

    rover = Rover(
        drive=attempt("drive", build_drive),
        pan_tilt=attempt("pan_tilt", build_pan_tilt),
        camera=CameraFeed(open_camera),
        voice=Output("voice", speak),
        battery=Gauge("battery", read_battery, BATTERY_CHECK_EVERY),
        distance=attempt("distance", build_distance),
        gyro=attempt("gyroscope", build_gyro),
        problems=problems,
    )
    rover.greeter = attempt("faces", lambda: Greeter(rover.camera.latest, rover.greet, mount=rover))
    rover.self_driving = attempt("self-driving", build_self_driving)
    with rover._lock:
        rover._problems.update(problems)
    rover.screen = Face(rover.expression)
    rover.power_off = lambda: power_off(rover._power_off_failed)
    return rover
