"""Terminal browser checks against dist, with labelled MOCK quote fixtures.
PYTHONPATH=/home/hatch/.local/lib/python3.12/site-packages python3 tests/nightdesk.spec.py
"""
import json
import os
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, expect

DIST = Path(__file__).resolve().parents[1] / 'dist'
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'), args=os.environ.get('PLAYWRIGHT_CHROMIUM_ARGS', '').split())
    for width in (320, 390, 768, 1280):
        page = browser.new_page(viewport={'width': width, 'height': 1000}, reduced_motion='reduce')
        errors = []
        page.on('pageerror', lambda err: errors.append(str(err)))
        ticks = [0]
        def serve(route):
            url = urlparse(route.request.url)
            if url.path.endswith('/quotes/dual'):
                ticks[0] += 1
                ts = page.evaluate('Date.now()')
                route.fulfill(status=200, content_type='application/json', body=json.dumps({
                    'source': 'MOCK', 'spot': {'price': 2600 + ticks[0] / 100, 'ts': ts},
                    'broker': {'label': 'MOCK fixture', 'bid': 2599.9, 'ask': 2600.1, 'ts': ts}}))
            elif url.path in ('/', '/index.html'):
                route.fulfill(path=str(DIST / 'index.html'))
            elif (DIST / url.path.lstrip('/')).is_file():
                route.fulfill(path=str(DIST / url.path.lstrip('/')))
            else:
                route.abort()
        page.route('**/*', serve)
        page.add_init_script("localStorage.setItem('gq-agent-roam', 'false')")
        page.goto('http://terminal.test')
        desk = page.locator('.gold-terminal')
        expect(desk).to_be_visible()
        expect(desk.locator('h1')).to_have_text('GOLD TERMINAL')
        expect(desk.locator('.gt-agent')).to_have_count(8)
        expect(page.locator('.gq-crew-layer')).to_have_count(1)
        expect(desk.get_by_label('双源实时金价')).to_be_visible()
        expect(desk.locator('.gt-network')).to_contain_text('SESSION')
        expect(desk.locator('.gt-chart-note')).to_contain_text('24H — 未提供')
        expect(desk.locator('.gt-account')).to_contain_text('10,000.00')
        expect(desk.locator('.gt-agent[data-state="UNKNOWN"]')).to_have_count(1)
        assert desk.locator('.gt-log-row').count() == 0
        overflow = page.evaluate('document.documentElement.scrollWidth > innerWidth')
        assert not overflow, f'page horizontal overflow at {width}'
        bounds = desk.bounding_box()
        assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width + 1, bounds
        agents = desk.locator('.gt-agents').bounding_box()
        funnel = desk.locator('.gt-funnel').bounding_box()
        if width < 980:
            assert funnel['y'] > agents['y'] + agents['height'] - 1, (agents, funnel)
        else:
            assert funnel['x'] > agents['x'] + agents['width'], (agents, funnel)
        # Use the existing CrewLayer control, not a new page-side simulation.
        page.get_by_role('button', name='打开 CREW 协作控制台').click()
        panel = page.get_by_role('dialog')
        expect(panel).to_be_visible()
        panel.get_by_role('button', name='模拟信号', exact=True).click()
        page.get_by_role('button', name='关闭 agent 状态面板').click()
        expect(desk.locator('.gt-trade-symbol')).to_contain_text('XAUUSD')
        expect(desk.locator('.gt-log-enter')).to_have_count(1)
        expect(desk.locator('.gt-node.gt-exec')).to_contain_text('LIVE · PAPER')
        expect(desk.locator('.gt-agent').filter(has=page.locator('h3', has_text='EXECUTOR'))).to_contain_text('LIVE')
        expect(desk.locator('.gt-trade-data')).to_contain_text('DEMO：本地 PAPER 协作信号')
        desk.locator('.gt-log').scroll_into_view_if_needed()
        page.wait_for_timeout(1100)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), f'filled page overflow at {width}'
        # Hidden-tab processing and CSS animation pause are observable without background sleeps.
        page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true, value:true}); document.dispatchEvent(new Event('visibilitychange'))")
        expect(desk).to_have_attribute('data-motion', 'false')
        expect(page.locator('.gq-crew-layer')).to_have_class('gq-crew-layer is-hidden')
        page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true, value:false}); document.dispatchEvent(new Event('visibilitychange'))")
        assert not errors, errors
        desk.screenshot(path=f'/tmp/gold-terminal-{width}.png')
        print(f'PASS {width}px: eight roles, live PAPER fill, log, dual quotes, CrewLayer, no overflow, hidden pause')
        page.close()
    browser.close()
