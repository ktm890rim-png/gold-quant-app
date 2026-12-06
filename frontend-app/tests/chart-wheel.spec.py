"""Chart desk browser regression checks against the production build.
PYTHONPATH=/home/hatch/.local/lib/python3.12/site-packages python3 tests/chart-wheel.spec.py
"""
import os
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, expect

DIST = Path(__file__).resolve().parents[1] / 'dist'
OUT = Path('/tmp/chart-wheel-checks')
OUT.mkdir(exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'), args=os.environ.get('PLAYWRIGHT_CHROMIUM_ARGS', '--no-sandbox').split())
    for width in (320, 390, 768, 1280, 1600):
        page = browser.new_page(viewport={'width': width, 'height': 1000}, reduced_motion='reduce')
        errors = []
        page.on('pageerror', lambda err: errors.append(str(err)))
        def serve(route):
            url = urlparse(route.request.url)
            if url.path in ('/', '/index.html'):
                route.fulfill(path=str(DIST / 'index.html'))
            elif (DIST / url.path.lstrip('/')).is_file():
                route.fulfill(path=str(DIST / url.path.lstrip('/')))
            else:
                route.abort()
        page.route('**/*', serve)
        page.goto('http://chart.test')
        page.get_by_role('button', name='图表', exact=True).click()
        desk = page.locator('.chart-desk-light')
        expect(desk).to_be_visible()
        expect(desk.locator('.dw-agent')).to_have_count(9)
        expect(page.locator('.gq-crew-layer')).to_have_count(1)
        expect(desk.get_by_label('OHLC 数据窗口')).to_contain_text('EMA')
        expect(desk.locator('[data-agent-chart] canvas').first).to_be_visible()
        expect(desk.get_by_label('双源实时金价')).to_be_visible()
        assert desk.evaluate('(el) => getComputedStyle(el).backgroundColor') == 'rgb(244, 246, 251)'
        assert desk.locator('.dw-rotor').evaluate('(el) => getComputedStyle(el).animationName') == 'none'
        assert desk.locator('[data-agent-chart]').evaluate('(el) => el.getBoundingClientRect().height') >= 520
        assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), f'overflow {width}'
        assert desk.evaluate('(el) => el.scrollWidth <= el.clientWidth'), f'desk overflow {width}'
        # All layer toggles, auxiliary panes, and indicator parameters remain usable.
        for label in ('MA', 'BB', 'VWAP', 'DC', 'Order blocks', 'FVG', 'BOS / CHoCH', '流动性'):
            control = desk.get_by_role('button', name=label, exact=True)
            control.click()
            expect(control).to_have_attribute('aria-pressed', 'true')
        for label in ('信号标记', '持仓价格线', '交易时段 UTC'):
            control = desk.get_by_role('button', name=label, exact=True)
            control.click(); expect(control).to_have_attribute('aria-pressed', 'false')
            control.click(); expect(control).to_have_attribute('aria-pressed', 'true')
        desk.get_by_role('button', name='ATR +', exact=True).click()
        expect(desk.get_by_label('OHLC 数据窗口')).to_contain_text('ATR')
        desk.get_by_role('button', name='指标', exact=True).click()
        expect(desk.locator('.dw-studio')).to_be_visible()
        desk.get_by_role('button', name='隐藏指标', exact=True).click()
        for tf in ('M1', 'H1', 'M5'):
            desk.get_by_role('button', name=tf, exact=True).click()
            page.wait_for_timeout(150)
        desk.get_by_role('button', name='主图 收起', exact=True).click()
        desk.get_by_role('button', name='主图 展开', exact=True).click()
        desk.get_by_role('button', name='VOL −', exact=True).click()
        desk.get_by_role('button', name='VOL +', exact=True).click()
        if width == 1280:
            page.get_by_role('button', name='打开 CREW 协作控制台').click()
            dialog = page.get_by_role('dialog')
            expect(dialog).to_be_visible()
            dialog.get_by_role('button', name='模拟信号', exact=True).click()
            page.get_by_role('button', name='关闭 agent 状态面板').click()
            expect(desk.locator('.dw-open-position')).to_have_count(1)
            expect(desk.locator('.dw-call')).to_have_text('BUY↗')
            expect(desk.locator('.dw-log-enter')).to_have_count(1)
            expect(desk.locator('.dw-transaction')).to_contain_text('DEMO')
            # Hidden tabs pause rotation; reduced motion stays static.
            page.emulate_media(reduced_motion='no-preference')
            expect(desk.locator('.dw-overview')).to_have_attribute('data-motion', 'true')
            assert desk.locator('.dw-rotor').evaluate('(el) => getComputedStyle(el).animationPlayState') == 'running'
            page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true,get:()=>true}); document.dispatchEvent(new Event('visibilitychange'))")
            expect(desk.locator('.dw-overview')).to_have_attribute('data-motion', 'false')
            assert desk.locator('.dw-rotor').evaluate('(el) => getComputedStyle(el).animationPlayState') == 'paused'
            page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true,get:()=>false}); document.dispatchEvent(new Event('visibilitychange'))")
            page.emulate_media(reduced_motion='reduce')
        desk.scroll_into_view_if_needed()
        page.locator('.app-main').evaluate('(el) => el.scrollTop = 0')
        page.screenshot(path=str(OUT / f'desk-{width}.png'))
        page.locator('.app-main').evaluate('(el) => { el.style.overflow = "visible"; el.style.flex = "none"; el.style.maxHeight = "none"; }')
        page.screenshot(path=str(OUT / f'desk-full-{width}.png'), full_page=True)
        assert not errors, (width, errors)
        # The neighboring page retains the dark palette and the crew stays mounted.
        page.get_by_role('button', name='夜盘台', exact=True).click()
        expect(page.locator('.chart-desk-light')).to_have_count(0)
        expect(page.locator('.gold-terminal')).to_be_visible()
        assert page.locator('.gold-terminal').evaluate('(el) => getComputedStyle(el).backgroundColor') != 'rgb(244, 246, 251)'
        print(f'PASS chart wheel {width}px; no runtime errors, chart controls intact')
        page.close()
    browser.close()
