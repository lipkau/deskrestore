import unittest

from omarchy_reopen_windows.schedule import (
    DEBOUNCE,
    FEWER_WINDOWS,
    LONGEST_DEBOUNCE,
    NO_WINDOWS,
    RECONCILE,
    Schedule,
    ShrinkGuard,
)


class Looking(unittest.TestCase):
    def test_waits_for_rest_but_not_forever(self) -> None:
        schedule = Schedule(0.0)
        schedule.looked(0.0)
        self.assertEqual(schedule.wait(0.0), RECONCILE)
        schedule.changed(1.0)
        self.assertEqual(schedule.wait(1.0), DEBOUNCE)
        now = 1.0
        while schedule.wait(now) > 0:
            now += DEBOUNCE / 2
            schedule.changed(now)
        self.assertAlmostEqual(now, 1.0 + LONGEST_DEBOUNCE, delta=DEBOUNCE)


class FewerWindows(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = ShrinkGuard(0)
        self.assertTrue(self.guard.may_save(["a", "b", "c"], 0.0))
        self.guard.saved(["a", "b", "c"])

    def test_saves_more_windows_at_once(self) -> None:
        self.assertTrue(self.guard.may_save(["a", "b", "c", "d"], 1.0))

    def test_believes_a_closed_window_after_a_while(self) -> None:
        self.assertFalse(self.guard.may_save(["a", "b"], 100.0))
        self.assertFalse(self.guard.may_save(["a", "b"], 99.9 + FEWER_WINDOWS))
        self.assertTrue(self.guard.may_save(["a", "b"], 100.0 + FEWER_WINDOWS))

    def test_a_new_window_does_not_hide_one_that_went(self) -> None:
        self.assertFalse(self.guard.may_save(["a", "b", "d"], 100.0))

    def test_each_further_loss_starts_the_wait_again(self) -> None:
        self.assertFalse(self.guard.may_save(["a", "b"], 100.0))
        self.assertFalse(self.guard.may_save(["a"], 109.0))
        self.assertFalse(self.guard.may_save(["a"], 111.0))
        self.assertFalse(self.guard.may_save([], 118.0))
        self.assertFalse(self.guard.may_save([], 117.9 + NO_WINDOWS))
        self.assertTrue(self.guard.may_save([], 118.0 + NO_WINDOWS))

    def test_a_window_that_comes_back_ends_the_wait(self) -> None:
        self.assertFalse(self.guard.may_save(["a", "b"], 100.0))
        self.assertTrue(self.guard.may_save(["a", "b", "c"], 101.0))
        self.assertFalse(self.guard.may_save(["a", "b"], 111.0))

    def test_after_a_start_it_compares_with_the_number_of_saved_windows(self) -> None:
        guard = ShrinkGuard(2)
        self.assertFalse(guard.may_save(["a"], 0.0))
        self.assertTrue(guard.may_save(["a", "b"], 1.0))
