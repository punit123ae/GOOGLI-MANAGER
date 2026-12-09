import os, shutil, tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright
import base64,json,time,os
root=Path(__file__).resolve().parents[1];s=root/'site';now=int(time.time());fixture={'as_of':now,'owner':{'name':'Test owner'},'servers':[{'id':'123','name':'Test Cricket Workspace','updated':now-10,'bytes':187524,'players':50,'teams':16,'matches':10,'competitions':2,'sync_key_configured':True,'enabled':True,'mask':False,'extra_roles':[],'base_roles':[],'base_mask':False,'policy_updated':None}],'sessions':{'active':1,'expired_pending_cleanup':0},'rate':{'active_buckets':3},'traffic':[{'route':'/api/me','total':12,'errors':0,'limited':0},{'route':'/api/snapshot','total':6,'errors':1,'limited':0}],'events':[{'last_seen':now,'route':'/api/sync','status':200,'n':1}],'storage':{'snapshot_bytes':187524,'snapshot_count':1}}
html=(root/'admin-template.html').read_text().replace('/logo.png','data:image/png;base64,'+base64.b64encode((s/'logo.png').read_bytes()).decode()).replace('<link rel="stylesheet" href="/admin.css">','<style>'+(s/'admin.css').read_text()+'</style>').replace('<script defer src="/admin.js"></script>','')
html=html.replace('</body>','<script>window.fetch=async()=>new Response(JSON.stringify('+json.dumps(fixture)+'));</script><script>'+(s/'admin.js').read_text()+'</script></body>')
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=os.getenv('GM_CHROMIUM_PATH') or shutil.which('chromium') or p.chromium.executable_path,headless=True,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu']);
 for width,height in [(1440,900),(390,844),(320,740),(768,1024)]:
  page=b.new_page(viewport={'width':width,'height':height});errors=[];page.on('pageerror',lambda e:errors.append(str(e)));page.set_content(html,wait_until='domcontentloaded');page.wait_for_selector('#metrics .metric strong');page.wait_for_timeout(900);assert page.locator('#status').inner_text()=='Backend online';assert page.locator('.brand img').evaluate('e=>e.complete&&e.naturalWidth>0');assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1');assert page.locator('.policy').count()==1;assert page.locator('#trafficbody tr').count()==2;assert not errors,errors
  if width in [1440,390]:page.screenshot(path=str(Path(os.getenv('GM_TEST_ARTIFACTS',tempfile.gettempdir())) / f'googli-v11-admin-{width}.png'),animations='disabled')
  print('PASS admin mock rendering, logo and viewport',width,flush=True);page.close()
 b.close()
