import os, shutil, tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright
import base64,re
SITE=Path(__file__).resolve().parents[1]/'site'
logo='data:image/png;base64,'+base64.b64encode((SITE/'logo.png').read_bytes()).decode()
html=(SITE/'index.html').read_text().replace('/logo.png',logo).replace('<link rel="stylesheet" href="style.css">','<style>'+(SITE/'style.css').read_text()+'</style>')
html=re.sub(r'<script defer src="(?:app|fx)\.js"></script>','',html)
html=html.replace('</body>','<script>window.fetch=async()=>new Response(JSON.stringify({user:null,guilds:[],admin:false}));</script><script>'+(SITE/'fx.js').read_text()+'</script><script>'+(SITE/'app.js').read_text().replace('/logo.png',logo)+'</script></body>')
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=os.getenv('GM_CHROMIUM_PATH') or shutil.which('chromium') or p.chromium.executable_path,headless=True,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu'])
 for width,height in [(1440,900),(390,844),(320,640),(768,1024)]:
  pg=b.new_page(viewport={'width':width,'height':height},device_scale_factor=1,has_touch=width<600);pg.set_default_timeout(12000);errors=[];pg.on('pageerror',lambda e:errors.append(str(e)));pg.set_content(html,wait_until='domcontentloaded');pg.wait_for_selector('#brandIntro:not([hidden])');assert pg.locator('#landing').evaluate('e=>e.inert');pg.wait_for_timeout(2300)
  if width in (1440,390):pg.screenshot(path=str(Path(os.getenv('GM_TEST_ARTIFACTS',tempfile.gettempdir())) / f'googli-v12-logo-{width}.png'))
  assert pg.locator('.introEmblem').evaluate('e=>+getComputedStyle(e).opacity')>.8
  assert pg.locator('#introSkip').is_visible()
  if width in (1440,390):
   pg.wait_for_timeout(2700);pg.screenshot(path=str(Path(os.getenv('GM_TEST_ARTIFACTS',tempfile.gettempdir())) / f'googli-v12-stadium-{width}.png'));pg.wait_for_selector('#brandIntro',state='hidden')
  else:pg.locator('#introSkip').click();pg.wait_for_selector('#brandIntro',state='hidden')
  assert not pg.locator('#landing').evaluate('e=>e.inert');assert pg.evaluate('document.documentElement.scrollWidth<=innerWidth');assert not errors,errors
  pg.locator('#replayIntro').click();pg.wait_for_selector('#brandIntro:not([hidden])');pg.keyboard.press('Escape');pg.wait_for_selector('#brandIntro',state='hidden');assert not errors,errors;print('PASS',width,'intro / skip or autoplay / replay / Escape / no overflow',flush=True);pg.close()
 pg=b.new_page(viewport={'width':390,'height':844},reduced_motion='reduce');pg.set_content(html,wait_until='domcontentloaded');assert pg.locator('#brandIntro').is_hidden();assert not pg.locator('#landing').evaluate('e=>e.inert');print('PASS reduced motion',flush=True);pg.close();b.close()

