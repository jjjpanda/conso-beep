import unittest
from unittest import mock

from conso_beep import haptics


class HapticsTest(unittest.TestCase):
    def test_taps_follow_gate(self):
        hits = []
        with (
            mock.patch.object(haptics, "actuator", return_value=lambda: hits.append(1)),
            mock.patch.object(haptics.threading, "Thread", side_effect=lambda target, daemon: mock.Mock(start=target)),
            mock.patch.object(haptics.time, "sleep"),
        ):
            self.assertFalse(haptics.with_taps(lambda: False, 3)())
            self.assertTrue(haptics.with_taps(lambda: True, 3)())
            self.assertTrue(haptics.with_taps(lambda: True, 0)())
        self.assertEqual(len(hits), 3)

    def test_taps_fire_once_per_gate(self):
        with mock.patch.object(haptics, "tap") as tap:
            before_play = haptics.with_taps(lambda: True, 2)
            self.assertTrue(before_play())
            self.assertTrue(before_play())
        tap.assert_called_once_with(2)

    def test_no_actuator_off_mac(self):
        haptics._load_actuator.cache_clear()
        with mock.patch.object(haptics.sys, "platform", "linux"):
            self.assertIsNone(haptics.actuator())
            with mock.patch.object(haptics.threading, "Thread") as thread:
                haptics.warm()
            thread.assert_not_called()
        haptics._load_actuator.cache_clear()
