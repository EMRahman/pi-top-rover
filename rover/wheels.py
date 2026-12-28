"""Notices when one wheel isn't keeping up with the other.

There are two ways that can happen, and each needs its own check:

- The motor itself turns too slowly, because something is stuck in the wheel or a cable
  is loose. The counter in each motor shows that.
- The motor turns as it should but the wheel slips on it, because a bolt is loose. The
  counters can't see that: they count the motor, not the wheel. But the robot then veers
  to one side while the counters say it is going straight, and the gyroscope in the
  pi-top's expansion plate feels it turn.

Nothing here touches hardware: robot.py passes the readings in.
"""

import math
from collections import deque

# How much less one wheel must do than the other to count, from 0 to 1. Make this
# bigger if the page complains about good wheels, or smaller if it misses a bad one.
WHEEL_GAP = 0.25
STRIKES = 3  # How many stretches in a row must look wrong, or right again.

SETTLE = 0.5  # Seconds for the motors, and the small wheel at the back, to settle.
STRETCH = 0.15  # metres each wheel should travel in one stretch; counters move in 2 cm steps
TURN_STRETCH = 0.08  # The same when turning on the spot, which is over sooner.
SLOWEST = 0.05  # metres per second; slower than this, the counters say too little
SAME = 0.2  # Speeds this close, as a part of the faster one, count as the same.
LONGEST_GAP = 0.5  # Seconds without a reading before starting again.

STILL = 1.0  # Seconds after stopping before the robot is surely still.
STILL_READINGS = 5  # How many to compare, to see that it is still.
STILL_KEPT = 40  # How many to average, once there are that many. The map needs a good average.
STILL_SPREAD = 2.0  # degrees per second; if readings differ by more, someone is moving it


class Strikes:
    """Remembers which wheel looks bad, so that one bump is not enough to blame it."""

    def __init__(self):
        self.fault = None
        self._suspect = None
        self._count = 0

    def add(self, wheel):
        """wheel is "left", "right", or None if both did well."""
        if wheel is None:
            self._count = max(0, self._count - 1)
            if not self._count:
                self.fault = None
        elif wheel == self._suspect:
            self._count = min(STRIKES, self._count + 1)
            if self._count == STRIKES:
                self.fault = wheel
        else:
            self._suspect, self._count, self.fault = wheel, 1, None


def slower(right_is_missing):
    """Which wheel to blame, given how much less the right one did than the left."""
    if abs(right_is_missing) <= WHEEL_GAP:
        return None
    return "right" if right_is_missing > 0 else "left"


def rates(rows):
    """Fit a straight line to each column against the first, which is the time."""
    middle = [sum(column) / len(rows) for column in zip(*rows)]
    spread = sum((row[0] - middle[0]) ** 2 for row in rows)
    return [sum((row[0] - middle[0]) * (row[i] - middle[i]) for row in rows) / spread
            for i in range(1, len(middle))]


class WheelCheck:
    def __init__(self, separation):
        self._separation = separation  # metres between the wheels
        self._slow = Strikes()  # Going by the counters.
        self._slipping = Strikes()  # Going by the gyroscope.

        self._wanted = None  # The speeds this stretch began with.
        self._settled_at = 0.0
        self._rows = []  # Time, then how far each wheel should have gone, and did, and the turning.

        self._stopped_at = None
        self._still = deque(maxlen=STILL_KEPT)
        self._offset = None  # What the gyroscope says when nothing moves. It is never quite 0.
        self._up = None  # Which way is up for the gyroscope, learned by turning on the spot.
        self._ups = (0.0, 0.0, 0.0)

    @property
    def fault(self):
        """The wheel that isn't keeping up, "left" or "right", or None."""
        return self._slow.fault or self._slipping.fault

    def turning(self, spin):
        """How fast the robot is turning left, in radians per second, going by the gyroscope.

        None if there is no reading, or until both its resting value and which way is up are known.
        """
        felt = self._felt(spin)
        return sum(rate * part for rate, part in zip(felt, self._up)) if felt and self._up else None

    def _felt(self, spin):
        """A reading in radians per second, less what it says when nothing moves."""
        if self._offset is None or spin is None or any(map(math.isnan, spin)):
            return None
        return [math.radians(rate - offset) for rate, offset in zip(spin, self._offset)]

    def update(self, now, wanted, left, right, spin=None):
        """Take one set of readings.

        wanted: the speeds asked of the left and right wheel, in metres per second.
        left, right: how far the counters say each has gone, in metres.
        spin: the gyroscope's three numbers in degrees per second, if there are any.
        """
        if wanted == (0, 0):
            self._wanted, self._rows = None, []
            self._rest(now, spin)
            return
        self._stopped_at = None
        self._still.clear()
        if min(map(abs, wanted)) < SLOWEST:
            self._wanted, self._rows = None, []
            return
        if self._wanted is None or self._changed(wanted) or self._rows and now - self._rows[-1][0] > LONGEST_GAP:
            self._wanted, self._rows, self._settled_at = wanted, [], now + SETTLE
        if now < self._settled_at:
            return
        # A missing reading makes the turning "not a number" for the rest of this stretch.
        spin = spin or (math.nan,) * 3
        if not self._rows:
            self._rows = [(now, 0.0, 0.0, left, right, 0.0, 0.0, 0.0)]
            return
        before = self._rows[-1]
        passed = now - before[0]
        self._rows.append((now, before[1] + wanted[0] * passed, before[2] + wanted[1] * passed, left, right,
                           *(turned + rate * passed for turned, rate in zip(before[5:], spin))))
        on_the_spot = wanted[0] * wanted[1] < 0
        far = min(abs(self._rows[-1][1]), abs(self._rows[-1][2]))
        if far >= (TURN_STRETCH if on_the_spot else STRETCH) and len(self._rows) >= 5:
            rows, self._rows = self._rows, []
            self._judge(on_the_spot, *rates(rows))

    def _changed(self, wanted):
        most = SAME * max(map(abs, self._wanted))
        return any(abs(new - old) > most for new, old in zip(wanted, self._wanted))

    def _rest(self, now, spin):
        """While the robot stands still, learn what the gyroscope says then."""
        if self._stopped_at is None:
            self._stopped_at = now
        if spin is None or now - self._stopped_at < STILL:
            return
        self._still.append(spin)
        if len(self._still) < STILL_READINGS:
            return
        sides = list(zip(*self._still))
        if any(max(side[-STILL_READINGS:]) - min(side[-STILL_READINGS:]) > STILL_SPREAD for side in sides):
            self._still.clear()
            return
        self._offset = [sum(side) / len(side) for side in sides]

    def _judge(self, on_the_spot, want_left, want_right, left, right, *spin):
        turning = (right - left) / self._separation  # What the counters say, in radians per second.
        if on_the_spot:
            felt = self._felt(spin)
            # A slipping wheel makes these turns slower, but never the other way round.
            if felt and turning:
                self._learn_up([rate / turning for rate in felt])
            return

        share_left, share_right = left / want_left, right / want_right
        if max(share_left, share_right) < 0.5:
            return  # Both are held back, by a wall perhaps. That says nothing about either.
        self._slow.add(slower(share_left - share_right))

        straight = abs(want_left - want_right) <= SAME * max(abs(want_left), abs(want_right))
        veering = self.turning(spin)
        if straight and veering is not None:
            self._slipping.add(slower((turning - veering) * self._separation / ((left + right) / 2)))

    def _learn_up(self, up):
        """The pi-top may be fixed on any way round, so find out from a turn we asked for."""
        if not 0.3 < math.hypot(*up) < 1.5:
            return  # The wheels may be off the floor, or someone is holding the robot.
        self._ups = tuple(total * 0.8 + part for total, part in zip(self._ups, up))
        length = math.hypot(*self._ups)
        self._up = [part / length for part in self._ups] if length > 0.3 else None
