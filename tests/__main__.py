"""Runs every test, many at once, in about a minute.

    uv run --no-project --python 3.11 --with pillow python -m tests

It fails if any test failed or was skipped, and names each one. Its last line is for
the pull request.
"""

import json
import platform
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# How many parts to split the slow files into. Any other file is one part.
PARTS = {"tests.test_browser": 7, "tests.test_follow": 3, "tests.test_rover": 2, "tests.test_selfdrive": 3, "tests.test_sleep": 2}
TIME_LIMIT = 300  # Seconds. A part that takes longer is stuck, and is ended.


class Recorder(unittest.TextTestResult):
    """Writes down each result at once, so that they are kept even if the program dies."""

    def __init__(self, *args, file, **kwargs):
        super().__init__(*args, **kwargs)
        self.file = file

    def note(self, kind, test, text=""):
        name = getattr(test, "test_case", test).id()  # A subtest counts as part of its test.
        print(json.dumps([kind, name, text]), file=self.file, flush=True)

    def stopTest(self, test):
        super().stopTest(test)
        self.note("ended", test)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.note("skipped", test, reason)

    def addFailure(self, test, error):
        super().addFailure(test, error)
        self.note("failed", test, self.failures[-1][1])

    def addError(self, test, error):
        super().addError(test, error)
        self.note("failed", test, self.errors[-1][1])

    def addSubTest(self, test, subtest, error):
        super().addSubTest(test, subtest, error)
        if error is not None:
            kept = self.failures if issubclass(error[0], test.failureException) else self.errors
            self.note("failed", test, "{}\n{}".format(subtest, kept[-1][1]))

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self.note("failed", test, "It passed, but it is marked as one that fails.\n")


def run_part(results, names):
    """Run some tests in this program, and write how they went to a file."""
    with open(results, "w") as file:
        unittest.TextTestRunner(
            resultclass=lambda *args, **kwargs: Recorder(*args, file=file, **kwargs)
        ).run(unittest.defaultTestLoader.loadTestsFromNames(names))


def every_test(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from every_test(test)
        else:
            yield test


def split(names):
    """Deal out each file's tests in turn, like cards."""
    files = {}
    for name in names:
        files.setdefault(name.rsplit(".", 2)[0], []).append(name)
    parts = [tests[start::PARTS.get(file, 1)] for file, tests in files.items() for start in range(PARTS.get(file, 1))]
    return [part for part in parts if part]


def commit():
    """Which commit this is, and whether anything has changed since."""
    def git(*command):
        return subprocess.run(["git", *command], cwd=ROOT, check=True, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.strip()

    try:
        return "commit " + git("rev-parse", "--short", "HEAD") + (
            ", and some changes that weren't committed" if git("status", "--porcelain") else "")
    except (OSError, subprocess.CalledProcessError):
        return "commit unknown"


def run_all():
    started, version = time.monotonic(), commit()
    loader = unittest.TestLoader()
    names = [test.id() for test in every_test(loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT)))]
    if loader.errors:
        print("\n".join(loader.errors))
        print("No tests were run, because some couldn't be loaded.")
        return 1
    parts = split(names)
    print("Running {} tests in {} parts at once...".format(len(names), len(parts)), flush=True)

    ended, skipped, failed = set(), {}, {}
    with tempfile.TemporaryDirectory() as folder:
        running = []
        for number, part in enumerate(parts):
            results, output = Path(folder) / "{}.results".format(number), Path(folder) / "{}.txt".format(number)
            with open(output, "w") as file:
                running.append((part, results, output, subprocess.Popen(
                    [sys.executable, "-m", "tests", str(results), *part], cwd=ROOT,
                    stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT)))
        try:
            for part, results, output, program in running:
                try:
                    program.wait(max(0, started + TIME_LIMIT - time.monotonic()))
                    why = "Its program ended before this test did."
                except subprocess.TimeoutExpired:
                    program.kill()
                    program.wait()
                    why = "It was still not done after {} seconds.".format(TIME_LIMIT)
                for line in results.read_text().splitlines() if results.exists() else ():
                    kind, name, text = json.loads(line)
                    if kind == "ended":
                        ended.add(name)
                    elif kind == "skipped":
                        skipped[name] = text
                    else:
                        failed.setdefault(name, []).append(text)
                missing = [name for name in part if name not in ended]
                for name in missing:
                    failed.setdefault(name, []).append(why + "\n")
                if missing:
                    print("\nThe end of what that part printed:\n" + output.read_text(errors="replace")[-3000:])
        finally:
            for *_, program in running:
                if program.poll() is None:
                    program.kill()
                    program.wait()

    for name, reasons in failed.items():
        print("\nFAILED {}\n{}".format(name, "\n".join(reasons)))
    for name, reason in skipped.items():
        print("SKIPPED {}: {}".format(name, reason))
    if failed:
        print("\nThese failed:\n  " + "\n  ".join(failed))
    if skipped:
        print("\nA skipped test counts as a failure here. Add what it needs, and run them all again.")
    print("\nThat took {:.0f} seconds. For the pull request:".format(time.monotonic() - started))
    print("{} ran, {} failed, {} skipped, Python {}, {}".format(
        len(ended - set(skipped)), len(failed), len(skipped),
        ".".join(platform.python_version_tuple()[:2]), version))
    return 1 if failed or skipped or not names else 0


if __name__ == "__main__":
    if len(sys.argv) > 2:
        run_part(sys.argv[1], sys.argv[2:])
    else:
        sys.exit(run_all())
