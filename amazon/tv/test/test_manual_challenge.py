import os
import unittest
from unittest.mock import patch

from amazon.tv.manual_challenge import wait_for_manual_resolution


class Page:
    title = 'Robot Check'
    html = 'validateCaptcha'


class ManualChallengeTest(unittest.TestCase):
    def test_disabled_does_not_inspect_page(self):
        with patch.dict(os.environ, {'AMAZON_MANUAL_CHALLENGE': '0'}):
            self.assertIsNone(wait_for_manual_resolution(None, None, None))

    def test_requires_positive_validation_after_challenge_disappears(self):
        page = Page()
        now = [0]
        messages = []
        def sleep(_):
            now[0] += 1
            page.title, page.html = '', 'normal'
        with patch.dict(os.environ, {'AMAZON_MANUAL_CHALLENGE': '1'}):
            result = wait_for_manual_resolution(page, lambda p: now[0] >= 2,
                messages.append, timeout=4, interval=1, clock=lambda: now[0], sleep=sleep)
        self.assertTrue(result)
        self.assertEqual(now[0], 2)
        self.assertEqual(len(messages), 1)

    def test_timeout_is_failure_not_success(self):
        now = [0]
        with patch.dict(os.environ, {'AMAZON_MANUAL_CHALLENGE': '1'}):
            result = wait_for_manual_resolution(Page(), lambda p: True, lambda m: None,
                timeout=2, interval=1, clock=lambda: now[0],
                sleep=lambda n: now.__setitem__(0, now[0] + n))
        self.assertFalse(result)

    def test_non_challenge_does_not_notify(self):
        page = Page()
        page.title, page.html = 'Error', 'service unavailable'
        messages = []
        with patch.dict(os.environ, {'AMAZON_MANUAL_CHALLENGE': '1'}):
            self.assertIsNone(wait_for_manual_resolution(page, lambda p: True, messages.append))
        self.assertEqual(messages, [])


if __name__ == '__main__':
    unittest.main()
