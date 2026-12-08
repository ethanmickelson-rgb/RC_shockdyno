"""Checks for quarter_car.py.  Run from the repo folder:  py -m unittest

The reference numbers in test_matches_micksus were produced by MICKSUS's own
ride_freq.QuarterCar (Personal-Work v1.59.0) for the same physical corner; the
two agree to 3e-9 once MICKSUS's g = 386.4 in/s^2 is matched. The other tests
check limits that can be worked out by hand.
"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quarter_car as Q  # noqa: E402


def front_corner():
    return Q.corner_from_inputs(dict(Q.RC_DEFAULTS), "f", 60.33, 54.48)


class QuarterCarTests(unittest.TestCase):
    def test_inputs_to_wheel(self):
        c = front_corner()
        self.assertAlmostEqual(c.sprung_kg, 1.6 * 0.36 / 2 - 0.080, places=12)
        self.assertAlmostEqual(c.wheel_rate, 550.0 * 0.55 ** 2, places=9)      # N/m
        self.assertAlmostEqual(c.c_bump, 60.33 * 0.55 ** 2, places=9)
        self.assertAlmostEqual(c.tire_rate, 6530.0, places=9)

    def test_matches_micksus(self):
        c = front_corner()
        body, hop = c.modes_hz()
        self.assertAlmostEqual(body, 4.444441, places=5)
        self.assertAlmostEqual(hop, 46.051847, places=5)
        self.assertAlmostEqual(c.zeta_bump, 1.551147, places=5)
        r = c.response([4.4, 46.0], c.c_bump)
        np.testing.assert_allclose(r["body_travel"], [1.0896756651, 0.3727207373], rtol=1e-8)
        np.testing.assert_allclose(r["body_accel"], [84.926194961, 3174.9601670], rtol=1e-8)
        np.testing.assert_allclose(r["tire_deflection"], [0.0358928830, 1.8314773276], rtol=1e-8)
        np.testing.assert_allclose(r["suspension_travel"], [0.3260763932, 1.2271847589], rtol=1e-8)

    def test_low_and_high_frequency_limits(self):
        c = front_corner()
        r = c.response([1e-4, 1e5], c.c_reb)
        self.assertAlmostEqual(r["body_travel"][0], 1.0, places=6)       # body follows a slow road
        self.assertLess(r["suspension_travel"][0], 1e-6)
        self.assertLess(r["body_travel"][1], 1e-4)                       # and ignores a fast one
        self.assertAlmostEqual(r["tire_deflection"][1], 1.0, places=3)   # tire takes it all

    def test_single_mass_limit(self):
        # huge tire rate and tiny unsprung mass: base-excited single mass
        m, k, cc = 0.25, 200.0, 5.0
        c = Q.Corner(m, 1e-6, k, 1e9, cc, cc)
        for f in (1.0, 4.0, 12.0):
            w = 2 * np.pi * f
            hand = abs((k + 1j * cc * w) / (k - m * w ** 2 + 1j * cc * w))
            self.assertAlmostEqual(c.response(f, cc)["body_travel"][0], hand, places=5)
        p, fn, z = c.poles(cc)[0]
        self.assertAlmostEqual(fn, np.sqrt(k / m) / (2 * np.pi), places=4)
        self.assertAlmostEqual(z, cc / (2 * np.sqrt(k * m)), places=4)

    def test_overdamped_body_mode_gives_real_poles(self):
        c = front_corner()                                   # zeta about 1.5
        slow = c.poles(c.c_bump)[:2]
        self.assertTrue(all(abs(p.imag) < 1e-9 and z == 1.0 for p, _, z in slow))

    def test_bad_inputs(self):
        inp = dict(Q.RC_DEFAULTS, unsprung_kg_f=0.5)
        with self.assertRaises(ValueError):
            Q.corner_from_inputs(inp, "f", 50, 50)

    def test_placeholders_and_saving(self):
        import tempfile
        inp = dict(Q.RC_DEFAULTS)
        self.assertEqual(len(Q.placeholders_left(inp)), 6)
        inp["mr_f"] = 0.62
        self.assertNotIn("mr_f", Q.placeholders_left(inp))
        path = os.path.join(tempfile.mkdtemp(), "qc.json")
        Q.save_inputs(path, inp)
        self.assertEqual(Q.load_inputs(path)["mr_f"], 0.62)
        self.assertEqual(Q.load_inputs(path + "x")["mr_f"], Q.RC_DEFAULTS["mr_f"])

    def test_matlab_script_has_the_numbers(self):
        c = front_corner()
        txt = Q.matlab_script("front", c, [("B64_front2", 60.33, 54.48)], 0.55, 0.55)
        self.assertIn("'B64_front2'", txt)
        self.assertIn("60.3300", txt)
        self.assertIn(f"{c.sprung_kg:.5f}", txt)
        self.assertNotIn(chr(0x2014), txt)


if __name__ == "__main__":
    unittest.main()
