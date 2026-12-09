"""Browser integration with explicit gold-api response fixtures (no broker).
Run after bun run build:
PYTHONPATH=/home/hatch/.local/lib/python3.12/site-packages python3 tests/wlive.spec.py
"""
import json, os
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, expect
DIST=Path(__file__).resolve().parents[1]/'dist'
with sync_playwright() as p:
 browser=p.chromium.launch(headless=True,executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE',p.chromium.executable_path),args=['--no-sandbox','--no-zygote','--single-process','--disable-setuid-sandbox'])
 for width in (390,1280):
  page=browser.new_page(viewport={'width':width,'height':1000},reduced_motion='reduce')
  errors=[];requests=[];feed={'count':0,'failed':False}
  page.on('pageerror',lambda e:errors.append(str(e)))
  page.clock.install(time=1799028010000)
  def serve(route):
   url=urlparse(route.request.url);requests.append((route.request.method,url.path))
   if url.hostname=='api.gold-api.com':
    if feed['failed']:route.abort();return
    feed['count']+=1
    now=page.evaluate('Date.now()')
    route.fulfill(status=200,content_type='application/json',body=json.dumps({'price':3000+feed['count']/100,'updatedAt':now}))
   elif url.path.startswith('/api/'):
    route.abort()
   elif url.path in ('/','/index.html'):route.fulfill(path=str(DIST/'index.html'))
   elif (DIST/url.path.lstrip('/')).is_file():route.fulfill(path=str(DIST/url.path.lstrip('/')))
   else:route.abort()
  page.route('**/*',serve)
  page.goto('http://wlive.test')
  page.get_by_role('button',name='夜盘台',exact=True).click()
  desk=page.locator('.gold-terminal')
  expect(desk.locator('.gt-account')).to_contain_text('1,000.00')
  page.clock.run_for(3000)
  expect(desk).to_contain_text('双策略已就绪 / ARMED')
  expect(desk).to_contain_text('live 1 根')
  expect(desk).to_contain_text('演示种子 (demo seed)')
  expect(desk.get_by_label('双策略模拟盘')).to_contain_text('52001')
  expect(desk.get_by_label('双策略模拟盘')).to_contain_text('52002')
  assert desk.locator('.gt-log-enter').count()==0
  page.clock.fast_forward(300000)
  expect(desk).to_contain_text('live 2 根')
  # Failure keeps last good value/time and never creates another live candle.
  feed['failed']=True
  page.clock.run_for(1200)
  expect(desk).to_contain_text('STALE / 未连接')
  expect(desk).to_contain_text('live 2 根')
  assert desk.locator('.gt-log-enter').count()==0
  feed['failed']=False
  page.clock.run_for(1200)
  # Restore a tagged paper position to exercise live valuation, F3 lines and reset.
  page.evaluate('''() => {
   const key='gold-live-paper-v1',s=JSON.parse(localStorage.getItem(key));
   s.positions=[{ticket:10,symbol:'XAUUSD',action:'buy',lot:.02,entry_price:3000,current_price:3000,sl:2990,tp:3020,profit:0,magic:52001,open_time:new Date().toISOString(),source:'api',strategyKey:'ultra_b',paperOnly:true,entryReason:'52001 ULTRA-B test fixture · gold-api.com',entryEquity:1000}];
   localStorage.setItem(key,JSON.stringify(s));
  }''')
  page.reload();page.get_by_role('button',name='夜盘台',exact=True).click()
  page.clock.run_for(3000)
  expect(page.locator('.gold-terminal').get_by_label('双策略模拟盘')).to_contain_text('0.02 lot')
  page.get_by_role('button',name='图表',exact=True).click()
  chart=page.locator('.chart-desk-light')
  expect(chart).to_contain_text('PAPER #10')
  expect(chart).to_contain_text('2990.00')
  expect(chart).to_contain_text('3020.00')
  expect(chart.locator('[data-agent-chart] canvas').first).to_be_visible()
  chart.screenshot(path=f'/tmp/wlive-chart-{width}.png')
  page.get_by_role('button',name='夜盘台',exact=True).click()
  page.get_by_role('button',name='重置模拟盘',exact=True).click()
  expect(page.locator('.gt-account')).to_contain_text('1,000.00')
  state=page.evaluate("JSON.parse(localStorage.getItem('gold-live-paper-v1'))")
  assert state['positions']==[] and state['account']['equity']==1000
  assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'),f'overflow {width}'
  assert not [(m,path) for m,path in requests if '/gateway/' in path or (m=='POST' and any(x in path for x in ['/manual/','/auto','/panic']))]
  assert not errors,errors
  page.screenshot(path=f'/tmp/wlive-terminal-{width}.png')
  print(f'PASS {width}px: ticking spot fixture, UTC M5 rollover, stale/no fabricated bar, two armed strategies, persisted position/F3, reset $1000, no broker writes, no page errors/overflow')
  page.close()
 browser.close()
