# Working on this project

Notes for anyone changing the code, and for AI coding agents. What the robot does
and how to use it is in [README.md](README.md).

## The order to work in

1. Change the code on your computer, on a branch.
2. Run the tests, and try the page with the practice robot. Neither needs a robot:
   ```
   python3 -m unittest
   python3 -m rover --dry-run
   ```
3. Copy it to the rover and try it there.
4. Only then merge to `main` and push. Other people run what is on `main`, and it
   moves a real robot, so don't push code that hasn't been on one.

Agents: ask before pushing, and before starting or stopping anything on the rover.

## Copying to the rover

The rover is `pi@pi-top.local`, and the program lives in `~/pi-top-rover`. Stop the
program there with Ctrl+C, then from this folder run:

```
rsync -av --delete --exclude /data --exclude .git --exclude __pycache__ --exclude '.lgd-nfy*' ./ pi@pi-top.local:pi-top-rover/
ssh -t pi@pi-top.local 'cd pi-top-rover && python3 -m rover'
```

- `--delete` removes anything on the rover that isn't here, so old files don't linger.
  Keep `--exclude /data`: that folder exists only on the rover and has no other copy.
- Check the folder name before running it. Pointed at another folder, it empties it.
- Two copies can't run at once: they would fight over the motors, camera and port 8080.

Before testing on the rover, lift the wheels off the floor. Check the PIN, video,
driving, that it stops when you let go, the camera mount and the faces. Test
auto-stop on the floor, away from stairs.

## Rules to keep

- **Never commit `data/`.** It holds face prints, photos and the PIN, and this
  repository is public. Don't print or copy its contents elsewhere either.
- **The motors must always stop** when the finger lifts, the connection drops, a part
  fails or the program ends. The tests cover this; don't loosen them.
- Every request except the page itself and `/pin` needs the PIN, and every request
  must pass the address check in `server.py`. New ones get both from `refused()`.
- Only `robot.py` touches hardware, and it imports `pitop` inside functions, so that
  everything else runs on any computer.
- Use only what the pi-top already has: the Python 3.11 standard library, `pitop`,
  Pillow, NumPy and OpenCV 4.6. The page is one file with no build step.
- Write messages and docs in plain words. Children use this.
