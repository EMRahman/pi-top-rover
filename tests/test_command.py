"""Tests of `python -m tests`, which runs all the others. It is tried on small made-up tests."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

START = "import os, unittest\nclass Made(unittest.TestCase):\n"
GOOD = "    def test_good(self): pass\n"


class CommandTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "tests").mkdir()
        (self.folder / "tests" / "__init__.py").touch()
        shutil.copy(Path(__file__).with_name("__main__.py"), self.folder / "tests")

    def run_with(self, **files):
        for name, text in files.items():
            (self.folder / "tests" / (name + ".py")).write_text(text)
        done = subprocess.run([sys.executable, "-B", "-m", "tests"], cwd=self.folder, text=True, timeout=60,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return done.returncode, done.stdout, done.stdout.splitlines()[-1]

    def git(self, *command):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                        "-c", "commit.gpgsign=false", *command], cwd=self.folder, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_all_pass(self):
        code, _, last = self.run_with(test_one=START + GOOD, test_two=START + GOOD)
        self.assertEqual(code, 0)
        self.assertRegex(last, r"^2 ran, 0 failed, 0 skipped, Python 3\.\d+, commit ")

    def test_failures_are_named(self):
        code, output, last = self.run_with(
            test_one=START + GOOD + "    def test_bad(self): self.assertEqual(1, 2)\n",
            test_two=START + "    def test_parts(self):\n        for n in (1, 2, 3):\n"
                             "            with self.subTest(n=n): self.assertEqual(n, 2)\n")
        self.assertEqual(code, 1)
        self.assertIn("FAILED tests.test_one.Made.test_bad\n", output)
        self.assertIn("FAILED tests.test_two.Made.test_parts\n", output)
        self.assertIn("(n=3)", output)
        self.assertIn("1 != 2", output)
        self.assertTrue(last.startswith("3 ran, 2 failed, 0 skipped, "), last)

    def test_skipped_ones_make_it_fail_and_say_what_they_need(self):
        code, output, last = self.run_with(
            test_one=START + GOOD + "    @unittest.skip('needs Pillow')\n    def test_picture(self): pass\n",
            test_two="import unittest\n@unittest.skip('needs Chrome')\n" + START.split("\n", 1)[1] + GOOD)
        self.assertEqual(code, 1)
        self.assertIn("SKIPPED tests.test_one.Made.test_picture: needs Pillow\n", output)
        self.assertIn("SKIPPED tests.test_two.Made.test_good: needs Chrome\n", output)
        self.assertTrue(last.startswith("1 ran, 0 failed, 2 skipped, "), last)

    def test_ones_that_did_not_finish_are_named(self):
        code, output, last = self.run_with(
            test_one=START + GOOD + "    def test_dies(self): os._exit(0)\n", test_two=START + GOOD)
        self.assertEqual(code, 1)
        self.assertIn("FAILED tests.test_one.Made.test_dies\n", output)
        self.assertIn("FAILED tests.test_one.Made.test_good\n", output)  # It was next, so it never ran.
        self.assertTrue(last.startswith("1 ran, 2 failed, 0 skipped, "), last)

    def test_one_that_cannot_start_is_named(self):
        code, output, _ = self.run_with(
            test_one=START + "    @classmethod\n    def setUpClass(cls): raise OSError('no node')\n" + GOOD)
        self.assertEqual(code, 1)
        self.assertIn("FAILED tests.test_one.Made.test_good\n", output)
        self.assertIn("no node", output)

    def test_a_file_that_cannot_be_loaded(self):
        code, output, _ = self.run_with(test_one=START + GOOD, test_two="import not_a_real_module\n")
        self.assertEqual(code, 1)
        self.assertIn("not_a_real_module", output)

    def test_no_tests(self):
        self.assertEqual(self.run_with()[0], 1)

    def test_says_which_commit_and_whether_it_was_changed(self):
        self.git("init")
        (self.folder / ".gitignore").write_text("__pycache__/\n")
        (self.folder / "tests" / "test_one.py").write_text(START + GOOD)
        self.git("add", ".")
        self.git("commit", "-m", "First")
        self.assertRegex(self.run_with()[2], r"commit [0-9a-f]{7,}$")
        last = self.run_with(test_one=START + GOOD + "\n")[2]
        self.assertRegex(last, r"commit [0-9a-f]{7,}, and some changes that weren't committed$")


if __name__ == "__main__":
    unittest.main()
