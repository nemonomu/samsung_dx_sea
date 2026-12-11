import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.amazon_base import AmazonBaseCrawler


class Clickable:
    def __init__(self, action):
        self.action = action

    def click(self):
        self.action()


class CheckpointPage:
    """Listing-side 'I am human' page; `ignored` button clicks leave the page unchanged."""

    url = 'https://www.amazon.com/checkpoint/continue'

    def __init__(self, shows=1, ignored=0):
        self.shows, self.ignored = shows, ignored
        self.checked = False
        self.box_clicks = self.button_clicks = 0

    def ele(self, selector, timeout=None):
        if self.shows <= 0:
            return None
        if 'continueCheck' in selector:
            return Clickable(self.click_box)
        if 'Continue shopping' in selector:
            return Clickable(self.click_button)
        return None

    def run_js(self, script):
        return self.checked if self.shows > 0 else None

    def click_box(self):
        self.box_clicks += 1
        self.checked = not self.checked

    def click_button(self):
        self.button_clicks += 1
        if not self.checked or self.ignored > 0:
            self.ignored -= 1
            return
        self.shows -= 1
        self.checked = False


class ListingCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.crawler = AmazonBaseCrawler.__new__(AmazonBaseCrawler)
        self.crawler.save_debug_html = lambda *args, **kwargs: None
        patcher = patch('common.amazon_base.time.sleep')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_checked_box_is_not_unchecked_when_page_does_not_change(self):
        self.crawler.page = page = CheckpointPage(shows=1, ignored=1)
        self.assertTrue(self.crawler.handle_continue_shopping())
        self.assertEqual((page.box_clicks, page.button_clicks), (1, 2))
        self.assertEqual(page.shows, 0)

    def test_new_checkpoint_page_is_checked_again(self):
        self.crawler.page = page = CheckpointPage(shows=2)
        self.assertTrue(self.crawler.handle_continue_shopping())
        self.assertEqual((page.box_clicks, page.button_clicks), (2, 2))


if __name__ == '__main__':
    unittest.main()
