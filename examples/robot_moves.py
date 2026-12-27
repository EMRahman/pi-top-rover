#!/usr/bin/env python3
"""Small, step-by-step movement demo for the pi-top [4] rover.

On the Pi:
    python3 examples/robot_moves.py           # Type a command at each prompt.
    python3 examples/robot_moves.py forward   # One short move, then exit.
    python3 examples/robot_moves.py --dry-run # Learn the commands without moving.

Uses the pi-top Python SDK and the standard rover motor connections.
API: https://pi-top-pi-top-python-sdk.readthedocs-hosted.com/en/stable/api_robotics.html
"""

import argparse
import signal
import sys
from time import sleep


# Check these against the labels where your rover's motors are plugged in.
LEFT_MOTOR_PORT = "M3"
RIGHT_MOTOR_PORT = "M0"

# Start gently: 20% of maximum speed, for half a second per command.
SPEED = 0.2
MOVE_SECONDS = 0.5
COMMANDS = ("forward", "backward", "left", "right", "stop")


def move(drive, command):
    """Show the Python command, move briefly, and stop before returning."""
    if command == "stop":
        print("drive.stop()", flush=True)
        if drive is not None:
            drive.stop()
        return

    print("drive.{}(speed_factor={})".format(command, SPEED), flush=True)
    try:
        if drive is not None:
            # These are the four Python commands that move the robot.
            if command == "forward":
                drive.forward(speed_factor=SPEED)
            elif command == "backward":
                drive.backward(speed_factor=SPEED)
            elif command == "left":
                drive.left(speed_factor=SPEED)
            elif command == "right":
                drive.right(speed_factor=SPEED)

            sleep(MOVE_SECONDS)
    finally:
        # Stop even if a movement fails or you press Ctrl+C.
        if drive is not None:
            drive.stop()
        print("drive.stop()", flush=True)


def interrupted(signum, frame):
    """Allow the cleanup below to run on termination or an SSH hangup."""
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=COMMANDS)
    parser.add_argument(
        "--dry-run", action="store_true", help="Print commands without using hardware."
    )
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, interrupted)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, interrupted)

    drive = None
    try:
        if args.dry_run:
            print("DRY RUN: no motors will move.")
        else:
            try:
                from pitop import DriveController
            except ImportError as error:
                parser.exit(
                    1,
                    "Could not import the pi-top DriveController.\n"
                    "Python: {}\n"
                    "Import error: {}\n"
                    "On the Pi, check the system Python with:\n"
                    "  /usr/bin/python3 -c 'from pitop import DriveController'\n"
                    "If pitop is missing, the official apt package is python3-pitop "
                    "(requires pi-top's apt repository).\n"
                    "Use --dry-run to print commands without hardware.\n".format(
                        sys.executable, error
                    ),
                )

            drive = DriveController(
                left_motor_port=LEFT_MOTOR_PORT, right_motor_port=RIGHT_MOTOR_PORT
            )
            drive.stop()

        print("Each move lasts {} seconds, then stops.".format(MOVE_SECONDS))
        if args.command:
            move(drive, args.command)
            return

        print("Type forward, backward, left, right, or stop. Type quit to finish.")
        print("Left and right turn on the spot. Ctrl+C also stops and exits.")
        while True:
            command = input("robot> ").strip().lower()
            if command in ("quit", "exit", "q"):
                break
            if command not in COMMANDS:
                print("Try: forward, backward, left, right, stop, or quit.")
                continue
            move(drive, command)
    except (KeyboardInterrupt, EOFError):
        print("\nFinishing.")
    finally:
        if drive is not None:
            drive.stop()
        print("Demo finished.")


if __name__ == "__main__":
    main()
