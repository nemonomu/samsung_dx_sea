"""Isolated headless local page test. Requires Playwright and OpenCV separately."""
import time
from pathlib import Path
import cv2
import numpy as np
from playwright.sync_api import sync_playwright


def image(data):
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=r'C:\Program Files\Google\Chrome\Application\chrome.exe')
    page = browser.new_page(viewport={'width': 900, 'height': 500}, device_scale_factor=1)
    page.goto(Path(__file__).with_name('gui_fixture.html').as_uri())
    for button, expected in [('click', 'clicked'), ('hold', 'held')]:
        template = image(page.locator('#' + button).screenshot())
        screenshot = image(page.screenshot())
        result = cv2.matchTemplate(screenshot, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(result)
        assert score > .99, (button, score)
        x += template.shape[1] / 2
        y += template.shape[0] / 2
        started = time.perf_counter()
        page.mouse.move(x, y)
        page.mouse.down()
        if button == 'hold':
            time.sleep(.8)
        page.mouse.up()
        actual = page.locator('#result').inner_text()
        assert actual == expected, (button, actual)
        print(f'{button}: score={score:.4f} position=({x:.0f},{y:.0f}) result={actual} elapsed={time.perf_counter()-started:.3f}s')
    browser.close()
