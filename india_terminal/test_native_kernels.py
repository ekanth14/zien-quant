"""C++ kernels must match their exact pure-Python reference implementations."""
import math
import os
import random
import unittest
from unittest import mock

import numpy as np

from . import analytics, native, quant_formulas

REQUIRE = os.environ.get("ZIEN_REQUIRE_NATIVE") == "1"


def data(n=400, seed=5):
    rng = random.Random(seed)
    return [rng.gauss(0.0004, 0.015) for _ in range(n)]


class NativeAvailability(unittest.TestCase):
    def test_native_loaded_when_required(self):
        if REQUIRE:
            self.assertEqual(native.backend(), "native", native.status())


@unittest.skipUnless(native.backend() == "native", f"native kernels unavailable: {native.status()}")
class NativeParityTests(unittest.TestCase):
    def test_permutation_edge_is_identical(self):
        r = data()
        rng = random.Random(2)
        votes = [float(rng.choice([-1, 0, 1])) for _ in r]
        real = sum(v * f for v, f in zip(votes, r))
        for seed in (1, 7, 99):
            self.assertEqual(native.perm_edge(votes, r, 300, seed, real), native.ref_perm_edge(votes, r, 300, seed, real))

    def test_random_timing_is_identical(self):
        r = data()
        for k in (1, 57, 200, 399):
            self.assertEqual(native.random_timing(r, k, 300, 11, 0.01), native.ref_random_timing(r, k, 300, 11, 0.01))

    def test_bootstrap_and_trade_shuffle_are_identical(self):
        r = data(150)
        a, b = native.bootstrap(r, 60, 40, 3), native.ref_bootstrap(r, 60, 40, 3)
        self.assertEqual(a, b)
        self.assertEqual(native.trade_shuffle_mdd(r[:30], 50, 4), native.ref_trade_shuffle_mdd(r[:30], 50, 4))

    def test_portfolio_paths_match(self):
        rng = np.random.default_rng(4)
        for days, paths, every in ((60, 501, 6), (61, 40, 7), (12, 1, 5), (0, 3, 6)):
            daily = rng.normal(0, .03, (days, paths))
            for managed in (False, True):
                args = daily, managed, .0003, -.05, -.12, .35, .2, every
                for a, b in zip(native.nav_paths(*args), native.ref_nav_paths(*args)):
                    self.assertEqual(a.shape, b.shape)
                    np.testing.assert_allclose(a, b, rtol=1e-12, atol=1e-12)

    def test_features_give_the_same_answer_without_the_library(self):
        work = (lambda: quant_formulas.monte_carlo(.15, .2, paths=300), lambda: analytics.garch11(np.array(data(700))))
        for f in work:
            fast = f()
            with mock.patch.object(native, "_lib", None):
                self.assertEqual(fast, f())

    def test_hurst_and_garch_match(self):
        r = data(1024)
        self.assertAlmostEqual(native.hurst_rs(r), native.ref_hurst_rs(r), places=12)
        for params in ((1e-6, 0.05, 0.9), (2e-6, 0.1, 0.85)):
            self.assertAlmostEqual(native.garch11_nll(r, *params), native.ref_garch11_nll(r, *params), places=8)
        self.assertTrue(math.isinf(native.garch11_nll(r, 1e-6, 0.5, 0.6)))


class ReferenceSanityTests(unittest.TestCase):
    def test_random_walk_hurst_near_half(self):
        h = native.ref_hurst_rs(data(2048, seed=8))
        self.assertTrue(0.4 < h < 0.65, h)

    def test_garch_of_a_price_that_never_moves(self):
        self.assertIsNone(analytics.garch11(np.zeros(400)))

    def test_fallback_counts_are_bounded(self):
        r = data(200)
        beat = native.random_timing(r, 50, 200, 1, -1e9)
        self.assertEqual(beat, 200)
        self.assertEqual(native.random_timing(r, 50, 200, 1, 1e9), 0)


if __name__ == "__main__":
    unittest.main()
