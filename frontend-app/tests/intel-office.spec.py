"""Office browser smoke checks against dist; no server or backend required.
Run: PYTHONPATH=/home/hatch/.local/lib/python3.12/site-packages python3 tests/intel-office.spec.py
"""
import os
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, expect

DIST = Path(__file__).resolve().parents[1] / 'dist'
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'))
    for width, reduced in [(390, 'no-preference'), (320, 'reduce'), (1100, 'reduce')]:
        page = browser.new_page(viewport={'width': width, 'height': 1000}, reduced_motion=reduced)
        errors = []
        requests = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        def serve(route):
            url = urlparse(route.request.url)
            if '/intel/feed' in url.path:
                requests.append(route.request.url)
                # Fail explicitly: the real service must generate its clearly labelled fallback.
                route.fulfill(status=503, content_type='application/json', body='{}')
            elif url.path in ('/', '/index.html'):
                route.fulfill(path=str(DIST / 'index.html'))
            elif (DIST / url.path.lstrip('/')).is_file():
                route.fulfill(path=str(DIST / url.path.lstrip('/')))
            else:
                route.abort()
        page.route('**/*', serve)
        page.add_init_script("localStorage.setItem('gq-agent-roam', 'false')")
        page.goto('http://office.test')
        page.clock.install()
        page.get_by_role('button', name='办公室', exact=True).click()
        office = page.locator('.intel-office')
        expect(office).to_be_visible()
        expect(office.locator('.io-actor')).to_have_count(6)
        expect(office.locator('.io-desk')).to_have_count(6)
        expect(office.locator('.io-role-chip', has_text='采集员')).to_have_count(2)
        expect(office.locator('.io-role-chip', has_text='整理员')).to_have_count(2)
        for image in office.locator('.io-body img').all():
            expect(image).to_have_js_property('complete', True)
            assert image.evaluate('(img) => img.naturalWidth > 0')
        page.clock.run_for(2000)
        expect(office.locator('.io-item')).to_have_count(4)
        assert len(requests) == 4, requests
        expect(office.locator('.io-demo-notice')).to_be_visible()
        expect(office.locator('.io-counter strong').nth(0)).to_have_text('4条')
        page.clock.run_for(2000)
        if reduced == 'no-preference':
            # Pause both rAF choreography and CSS animations with the document hidden.
            page.evaluate("Object.defineProperty(document, 'hidden', {configurable: true, value: true}); document.dispatchEvent(new Event('visibilitychange'))")
            expect(office).to_have_attribute('data-paused', 'true')
            before = office.locator('.io-actor').first.get_attribute('style')
            page.clock.run_for(1000)
            assert before == office.locator('.io-actor').first.get_attribute('style')
            assert office.locator('.io-body').first.evaluate("el => getComputedStyle(el).animationPlayState") == 'paused'
            # Reduced motion drains pending movement and renders available digest directly.
            page.emulate_media(reduced_motion='reduce')
            expect(office).to_have_attribute('data-reduced', 'true')
            page.evaluate("Object.defineProperty(document, 'hidden', {configurable: true, value: false}); document.dispatchEvent(new Event('visibilitychange'))")
            page.clock.run_for(4000)
        expect(office.locator('.io-board .io-demo').first).to_be_visible()
        expect(office.locator('.io-board-group li').first).to_be_visible()
        office.get_by_role('button', name='政策', exact=True).click()
        expect(office.locator('.io-item')).to_have_count(2)
        assert office.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1'), 'Office overflows horizontally'
        box = office.bounding_box()
        assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
        page.screenshot(path=f'/tmp/intel-office-{width}.png', full_page=True)
        page.get_by_role('button', name='夜盘台', exact=True).click()
        count = len(requests)
        page.clock.run_for(46000)
        assert len(requests) == count, 'Office feed continued after unmount'
        assert not errors, errors
        print(f'PASS {width}px: six originals/desks, service DEMO stream, grouped board, filters, no overflow, cleanup; reduced={reduced}')
        page.close()
    browser.close()
