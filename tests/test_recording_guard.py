"""a video that is still being recorded survives being deleted (a stand-in recorder, temp folder, no real OBS)."""
import os
import subprocess
import sys
import tempfile
import time
import unittest

GUARD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "vc-recording-guard")
WRITER = """
import sys, time
open('/proc/self/comm', 'w').write('vcfakerec')
f = open(sys.argv[1], 'wb')
for i in range(100000):
    f.write(b'%08d' % i); f.flush(); time.sleep(0.01)
"""


class Guard(unittest.TestCase):
    def setUp(self):
        os.makedirs(os.path.expanduser("~/.cache"), exist_ok=True)
        t = tempfile.TemporaryDirectory(dir=os.path.expanduser("~/.cache"))
        self.addCleanup(t.cleanup)
        self.d, self.v = t.name, t.name + "/a b.mp4"
        self.env = dict(os.environ, HOME=self.d, VC_GUARD_COMM="vcfakerec", VC_GUARD_QUIET="1")
        self.start_guard()
        self.rec = subprocess.Popen([sys.executable, "-c", WRITER, self.v])
        self.addCleanup(lambda: (self.rec.kill(), self.rec.wait()))
        self.link = self.d + "/.recording-safe/a b.mp4"
        self.until(lambda: os.path.exists(self.link))

    def start_guard(self):
        self.g = subprocess.Popen([GUARD], env=self.env, stdout=subprocess.DEVNULL)
        g = self.g
        self.addCleanup(lambda: (g.kill(), g.wait()))

    def until(self, f):
        end = time.time() + 6
        while not f():
            self.assertLess(time.time(), end, "timed out")
            time.sleep(0.05)

    def stop(self):
        self.rec.kill()
        self.rec.wait()

    def whole(self, path):
        with open(path, "rb") as f:
            b = f.read()
        n = len(b) // 8
        self.assertGreater(n, 2)
        self.assertEqual(b[:n * 8], b"".join(b"%08d" % i for i in range(n)))

    def test_deleted_comes_back_whole(self):
        os.unlink(self.v)
        self.until(lambda: os.path.exists(self.v))
        self.stop()
        self.until(lambda: not os.path.exists(self.link))
        self.whole(self.v)
        os.unlink(self.v)                             # the recording is over: now deleting works
        time.sleep(1.5)
        self.assertFalse(os.path.exists(self.v))

    def test_deleted_just_before_stop(self):
        os.unlink(self.v)
        self.stop()
        self.until(lambda: os.path.exists(self.v) and not os.path.exists(self.link))
        self.whole(self.v)

    def test_trash(self):
        for x in ("files", "info"):
            os.makedirs(f"{self.d}/.Trash-1000/{x}")
        open(self.d + "/.Trash-1000/info/a b.mp4.trashinfo", "w").close()
        os.rename(self.v, self.d + "/.Trash-1000/files/a b.mp4")
        self.until(lambda: os.path.exists(self.v))
        self.until(lambda: not os.listdir(self.d + "/.Trash-1000/files") and not os.listdir(self.d + "/.Trash-1000/info"))

    def test_rename_is_respected(self):
        os.rename(self.v, self.d + "/new.mp4")
        time.sleep(1.5)
        self.stop()
        self.until(lambda: not os.path.exists(self.link))
        self.assertFalse(os.path.exists(self.v))
        self.whole(self.d + "/new.mp4")

    def test_guard_killed_meanwhile(self):
        self.g.kill()
        self.g.wait()
        os.unlink(self.v)
        self.stop()
        self.start_guard()
        self.until(lambda: os.path.exists(self.v) and not os.path.exists(self.link))
        self.whole(self.v)


if __name__ == "__main__":
    unittest.main()
