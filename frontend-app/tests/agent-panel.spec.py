"""Browser regression: run `bun run build` first (no HTTP server needed).

Run with Python Playwright installed: python3 tests/agent-panel.spec.py
Override AGENT_TEST_URL / PLAYWRIGHT_CHROMIUM_EXECUTABLE as needed.
"""
import os
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, expect

URL = os.environ.get('AGENT_TEST_URL', 'http://agent.test')
TEXTS = ['紧急停止', '皮肤', '行为日志', '模拟信号', '自由活动']


def assert_contents(page):
    panel = page.get_by_role('dialog', name='自由活动 agent 状态')
    expect(panel).to_be_visible()
    for text in TEXTS:
        assert text in panel.inner_text(), f'Missing panel text: {text}'
    for skin in ['刀盾狗', '香蕉猫', '奶龙', '歪比巴卜', '巴巴博一', '八嘎狗']:
        expect(panel.get_by_role('button', name=f'切换到{skin}', exact=True)).to_have_count(1)
    expect(panel.get_by_role('checkbox')).to_have_count(5)
    for text in ['最新信号', '纸面风险分', '仅纸面']:
        assert text in panel.inner_text(), f'Missing panel content: {text}'
    return panel


def assert_bounds(page):
    panel = page.get_by_role('dialog').bounding_box()
    nav = page.get_by_role('navigation', name='主导航').bounding_box()
    assert panel and nav
    assert panel['x'] >= 0 and panel['y'] >= 0, panel
    assert panel['x'] + panel['width'] <= page.viewport_size['width'] + 1, panel
    assert panel['y'] + panel['height'] <= nav['y'] - 7, (panel, nav)


def center(sprite):
    box = sprite.bounding_box()
    assert box
    return box['x'] + box['width'] / 2, box['y'] + box['height'] / 2


with sync_playwright() as p:
    executable = os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE')
    browser = p.chromium.launch(headless=True, executable_path=executable)
    page = browser.new_page(viewport={'width': 390, 'height': 844}, reduced_motion='reduce')
    if not os.environ.get('AGENT_TEST_URL'):
        dist = Path(__file__).resolve().parents[1] / 'dist'
        def serve(route):
            path = dist / urlparse(route.request.url).path.lstrip('/')
            if path.is_file():
                route.fulfill(path=str(path))
            elif urlparse(route.request.url).path == '/':
                route.fulfill(path=str(dist / 'index.html'))
            else:
                route.abort()
        page.route('**/*', serve)
    page.add_init_script("localStorage.setItem('gq-agent-roam', 'false')")
    page.goto(URL)
    sprite = page.get_by_role('button', name='打开 agent 状态面板')
    expect(sprite).to_be_visible()
    sprite.click()
    panel = assert_contents(page)
    assert_bounds(page)
    print('PASS: sprite tap opens panel with every required control')

    page.get_by_role('button', name='关闭 agent 状态面板').click()
    expect(panel).to_have_count(0)
    x, y = center(sprite)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 50, y + 50, steps=5)
    page.mouse.up()
    expect(panel).to_have_count(0)
    print('PASS: drag does not open panel')

    x, y = center(sprite)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 6, y)
    page.mouse.up()
    expect(panel).to_have_count(0)
    print('PASS: movement at the 6px boundary is not a tap')

    x, y = center(sprite)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 12, y)
    page.mouse.move(x, y)
    page.mouse.up()
    expect(panel).to_have_count(0)
    print('PASS: dragging away and back does not become a tap')

    x, y = center(sprite)
    page.mouse.move(x, y)
    page.mouse.down()
    page.wait_for_timeout(400)
    page.mouse.up()
    expect(panel).to_have_count(0)
    print('PASS: long press does not open panel')

    x, y = center(sprite)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 3, y + 3)
    page.mouse.up()
    assert_contents(page)
    assert_bounds(page)
    page.mouse.click(5, 5)
    expect(panel).to_have_count(0)
    print('PASS: small tap jitter opens; backdrop closes')

    sprite.focus()
    page.keyboard.press('Enter')
    assert_contents(page)
    page.keyboard.press('Escape')
    expect(panel).to_have_count(0)
    print('PASS: keyboard open and Escape close')

    for width, height in [(320, 568), (844, 390), (1280, 800)]:
        page.set_viewport_size({'width': width, 'height': height})
        sprite.click()
        assert_contents(page)
        assert_bounds(page)
        page.get_by_role('button', name='关闭 agent 状态面板').click()
    print('PASS: sheet fits narrow, landscape, and desktop viewports')
    browser.close()
