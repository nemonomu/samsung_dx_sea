"""Single live PDP probe, isolated browser, no DB or account access."""
import os
import time
from DrissionPage import ChromiumOptions, ChromiumPage
from amazon.tv.continue_shopping import handle_product_interstitial, _asin, _security_page
from amazon.tv.amazon_tv_dt import extract_pdp_body_price
from lxml import html

asin = 'B0FV57TPWT'
url = 'https://www.amazon.com/dp/' + asin
capture = os.path.join(os.path.dirname(__file__), '..', '..', '..', 'logs', 'continue_live_probe')
options = ChromiumOptions().auto_port().headless()
options.set_browser_path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
page = ChromiumPage(options)
try:
    page.get(url)
    time.sleep(4)
    handled = handle_product_interstitial(page, url, capture)
    source = page.html
    current = _asin(page.url)
    restricted = _security_page(source, page.title)
    title = html.fromstring(source).xpath('normalize-space(string(//*[@id="productTitle"]))')
    price = extract_pdp_body_price(page, asin) if current == asin and title and not restricted else None
    print(f'LIVE: interstitial={handled} expected={asin} actual={current} title_present={bool(title)} restricted={restricted} price={price!r}')
    if handled is False or restricted or current != asin or not title:
        os.makedirs(capture, exist_ok=True)
        path = os.path.join(capture, 'live_failure.png')
        page.get_screenshot(path=path)
        print('LIVE failure screenshot:', path)
finally:
    page.quit()
