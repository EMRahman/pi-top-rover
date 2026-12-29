# Working on this project

Notes for anyone changing the code, and for AI coding agents. What the robot does
and how to use it is in [README.md](README.md) and [docs/GUIDE.md](docs/GUIDE.md).

Only helping someone set up or use the robot? Follow the guide. Don't change the code
unless they ask, but do keep to "Rules to keep" below, ask before starting or stopping
anything on the rover, and have them lift the wheels off the floor before the motors
first run.

## The order to work in

1. Change the code on your computer, on a branch.
2. Run every test, and try the page with the practice robot. Neither needs a robot:
   ```
   uv run --no-project --python 3.11 --with pillow python -m tests
   python3 -m rover --dry-run
   ```
   The first command takes about a minute. It uses the rover's version of Python, runs
   many tests at once, and fails if any test failed or was skipped.

   Some tests use the page in a hidden Chrome, with real keys and touches, and check
   what the practice robot was told to do. They need Node and Chrome (or Chromium). If
   Chrome isn't found, put the path of its program in `CHROME`. To run only those:
   ```
   python3 -m unittest -v tests.test_browser
   ```
   `python3 -m unittest` also runs every test, one at a time. It takes several minutes,
   and doesn't fail when tests are skipped.
3. Copy it to the rover and try it there.
4. Only then merge to `main` and push. Other people run what is on `main`, and it
   moves a real robot, so don't push code that hasn't been on one.

**Before opening a pull request, and again before pushing more changes to it**, run every
test on your own computer, with the first command in step 2. Open it only if nothing
failed and nothing was skipped, and paste the command's last line into it.

Tests don't run on GitHub, on purpose: nothing should be charged for. Don't add GitHub
Actions, or any other online service that runs tests. So nothing else will catch what
you skip. If a test fails on and off, mend it. Don't just run it again.

Agents: ask before pushing, and before starting or stopping anything on the rover.

## Copying to the rover

The rover is `pi@pi-top.local`, and the program lives in `~/pi-top-rover`. It normally
runs as a service that starts with the Pi (see docs/GUIDE.md). From this folder run:

```
rsync -av --delete --exclude /data --exclude .git --exclude __pycache__ --exclude '.lgd-nfy*' ./ pi@pi-top.local:pi-top-rover/
ssh pi@pi-top.local 'systemctl --user daemon-reload && systemctl --user restart rover'
ssh pi@pi-top.local 'journalctl _SYSTEMD_USER_UNIT=rover.service -n 30'
```

The log doesn't show the PIN. To see it, the user presses **Show it on the robot** on the
PIN page, or runs `python3 -m rover.pin` in `~/pi-top-rover` on the Pi. Agents: don't run that
for them. Logs from older versions may still show the PIN, so don't repeat it.

To run it by hand instead, `systemctl --user stop rover` first, then
`cd pi-top-rover && python3 -m rover`. Start the service again afterwards.


- `--delete` removes anything on the rover that isn't here, so old files don't linger.
  Keep `--exclude /data`: that folder exists only on the rover and has no other copy.
- Check the folder name before running it. Pointed at another folder, it empties it.
- To see what it would change first, use `-avn` in place of `-av`. It copies nothing, and lines
  starting with `deleting` show what would be removed.
- Two copies can't run at once. The second one stops before it touches the motors,
  because it can't have port 8080. Keep it that way.

Before testing on the rover, lift the wheels off the floor. Check the PIN, video,
driving, that it stops when you let go, the camera mount, the faces, sleeping and waking,
and **Show it on the robot**. For self-driving, check that it finds each ball, and every way of
stopping it, including closing the page and turning off the phone's Wi-Fi.
Test auto-stop on the floor, away from stairs. Only then try a chase there, with someone beside it.

## Rules to keep

- **Never commit `data/`.** It holds face prints, photos and the PIN, and this
  repository is public. Don't print or copy its contents elsewhere either.
- **Never put the PIN, its key or the cookie in a log or an error message.** `main()` in
  `server.py` prints the PIN only in a terminal, because people share logs.
- **The motors must always stop** when the finger lifts, the connection drops, a part
  fails or the program ends. The tests cover this; don't loosen them.
- **A stop is always obeyed, and a press that has timed out stays over.** Each press has
  its own number, sent with `/drive`. On the page, handle a key being let go before
  checking anything else, and call `letGo()` when something else takes over the keyboard.
- **Self-driving stops for anything, and only a new press of Go starts it.** Any stop from any page
  (even before Go, which may be on its way), a page that goes quiet, or a part that fails, hangs or is slow ends that number for good. It asks to drive
  through `Rover.drive_itself()`, for a moment at a time: only forwards, never faster than Slow, and only with
  Auto-stop on and a working sensor. A person always wins. New features go through `selfdrive.py`,
  which keeps to this for all of them.
- **Asleep means asleep.** `Rover._asleep` is checked where things happen, not only in
  `server.py`: nothing but `wake()` may turn the camera on, move the wheels or the mount,
  or make a sound. `/state` and `/frame` never count as somebody using the robot.
- Every request except the page itself and `/pin` needs the PIN, and every request
  must pass the address check in `server.py`. New ones get both from `refused()`.
- **Show it on the robot** works without the PIN, so the PIN goes only to the little screen.
  Never put it in the answer or `/state`, and never speak it.
- Only `robot.py` and `face.py` touch hardware, and they import `pitop` inside functions,
  so that everything else runs on any computer.
- The eyes run as a separate program (`python3 -m rover.face`), because pi-top's menu only
  gets the little screen back when the program using it ends.
- The camera is the only part whose power use shows (about 1.6 W on top of the Pi's 4.1 W),
  so it is off unless something asks `CameraFeed` for a picture. Don't poll it needlessly.
- Use only what the pi-top already has: the Python 3.11 standard library, `pitop`,
  Pillow, NumPy and OpenCV 4.6. The page is one file with no build step.
- Write messages and docs in plain words. Children use this.
