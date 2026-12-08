import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
import rules  # noqa: E402


def beat(avail=3000, pages=50, cpu=30, queue=1):
    return {"sys": {"avail_mb": avail, "pages_s": pages, "cpu": cpu, "cpu_queue": queue}}


CRASH_MSG = ("Faulting application name: myapp.exe, version: 1.0.0.0\n"
             "Faulting module name: myapp.exe, version: 1.0.0.0\n"
             "Exception code: 0xc0000005\n")


class CauseOfExit(unittest.TestCase):
    def test_normal_load_and_no_report(self):
        reasons, text = rules.cause_of_exit({"recent": [beat()] * 12})
        self.assertEqual(reasons, [])
        self.assertIn("no Windows crash report", text)

    def test_crash_report_is_parsed(self):
        _, text = rules.cause_of_exit({"recent": [beat()], "crash": [{"message": CRASH_MSG}]})
        self.assertEqual(text, "Windows: module myapp.exe, version: 1.0.0.0, code 0xc0000005")

    def test_low_memory_and_swapping(self):
        reasons, _ = rules.cause_of_exit({"recent": [beat(avail=250, pages=3000)] * 12})
        self.assertTrue(any("free memory" in r for r in reasons))
        self.assertTrue(any("swapping" in r for r in reasons))

    def test_page_reads_with_free_memory_are_not_swapping(self):
        reasons, _ = rules.cause_of_exit({"recent": [beat(avail=2700, pages=1500)] * 12})
        self.assertEqual(reasons, [])

    def test_display_driver_reset(self):
        reasons, _ = rules.cause_of_exit({"recent": [beat()], "system_errors": [{"id": 4101}]})
        self.assertTrue(any("display driver" in r for r in reasons))


class Leak(unittest.TestCase):
    def series(self, mb_per_h, hours=2.0, step=10, start=1000):
        n = int(hours * 3600 / step)
        return [(i * step, start + mb_per_h * i * step / 3600) for i in range(n)]

    def test_slope(self):
        self.assertAlmostEqual(rules.memory_slope_mb_per_h(self.series(200)), 200, places=6)

    def test_flat_is_not_a_leak(self):
        self.assertIsNone(rules.leak_finding(self.series(5), up_s=4 * 3600))

    def test_growth_is_a_leak(self):
        self.assertAlmostEqual(rules.leak_finding(self.series(300), up_s=4 * 3600), 300, places=6)

    def test_warm_up_is_ignored(self):
        # fast growth, but the process has only run 50 min: still its cache warm-up
        self.assertIsNone(rules.leak_finding(self.series(1000, hours=0.8), up_s=50 * 60))


class Swapping(unittest.TestCase):
    def test_needs_both_pages_and_low_memory(self):
        self.assertTrue(rules.is_swapping([(0, beat(avail=300, pages=2000))] * 20)[0])
        self.assertFalse(rules.is_swapping([(0, beat(avail=2000, pages=2000))] * 20)[0])


class Duration(unittest.TestCase):
    def test_dur(self):
        self.assertEqual(rules.dur(45), "45 s")
        self.assertEqual(rules.dur(600), "10 min")
        self.assertEqual(rules.dur(3 * 3600 + 5 * 60), "3 h 05 min")


if __name__ == "__main__":
    unittest.main()
