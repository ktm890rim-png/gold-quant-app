"""Offline render checks: real bundled historical library; all network blocked, no fabricated feed."""
import os,json
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright,expect
DIST=Path(__file__).resolve().parents[1]/'dist'
ART=Path(__file__).resolve().parents[2]/'reports/dispatch-screenshots';ART.mkdir(parents=True,exist_ok=True)
with sync_playwright() as p:
 browser=p.chromium.launch(headless=True,executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE','/opt/meta-chromium/chrome'),args=['--no-sandbox'])
 for width in (390,1280):
  page=browser.new_page(viewport={'width':width,'height':1000},reduced_motion='reduce');errors=[];requests=[]
  page.on('pageerror',lambda e:errors.append(str(e)))
  def serve(route):
   u=urlparse(route.request.url);requests.append(route.request.url)
   path=DIST/('index.html' if u.path in ('/','/index.html') else u.path.lstrip('/'))
   if u.hostname=='dispatch.test' and path.is_file():route.fulfill(path=str(path))
   else:route.abort()
  page.route('**/*',serve);page.goto('http://dispatch.test/#/dispatch');view=page.locator('.dispatch-view');expect(view).to_be_visible();expect(view).to_contain_text('CORE POOL / 110');expect(view).to_contain_text('2026-11-23');expect(view.locator('tbody tr')).to_have_count(10);expect(view).to_contain_text('main_M5_H1');expect(view).to_contain_text('0.0%');page.wait_for_timeout(2200)
  assert not errors,errors
  assert not page.evaluate('document.documentElement.scrollWidth>innerWidth'),width
  assert not any('/order' in r or '/mt5' in r or '/trade/' in r for r in requests),requests
  page.screenshot(path=str(ART/f'dispatch-{width}.png'),full_page=True)
  with page.expect_download() as dl:page.get_by_role('button',name='导出经验 JSON / 08:40 审核').click()
  data=json.loads(Path(dl.value.path()).read_text());assert data['segments']==[]
  page.reload();expect(page.locator('.dispatch-view')).to_be_visible();assert not errors,errors
  print(f'PASS dispatch {width}px: real seed/library, 10 matches, export, reload, no page errors, no order endpoints')
  page.close()
 browser.close()
