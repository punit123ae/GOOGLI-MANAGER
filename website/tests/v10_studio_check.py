import os, shutil, tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright
import time, os, re, json, base64
SITE=Path(__file__).resolve().parents[1]/'site'
fixture={'name':'Test Cricket Workspace','updated':int(time.time()),'competitions':[{'key':'main','label':'Main League Season One'},{'key':'side','label':'Second competition'}],'players':[{'name':f'Player {i} — Long test display name' if i==2 else f'Player {i}', 'competition':'main' if i<6 else 'side','runs':i*33,'balls':i*12,'wickets':i,'bowled':i*6,'conceded':i*22,'dismissals':i,'catches':i+1,'matches':i+1,'trend':[0,10,6,33,14+i]} for i in range(1,8)],'teams':[{'name':'A long team name to check mobile overflow','members':['Player 1','Player 2']}], 'matches':[{'a':'First fixture team','b':'Second fixture team','status':'Completed','start':int(time.time())}],'commands':[{'name':'+stats','description':'Player statistics'}]}
# Local browser test: the sandbox blocks URL navigation. Inline the local assets
# for the test only, and mock API responses. Production keeps external same-origin scripts.
HTML=(SITE/'index.html').read_text().replace('<link rel="stylesheet" href="style.css">','<style>'+(SITE/'style.css').read_text()+'</style>')
LOGO='data:image/png;base64,'+base64.b64encode((SITE/'logo.png').read_bytes()).decode()
HTML=HTML.replace('/logo.png',LOGO)
HTML=re.sub(r'<script defer src="(?:app|fx)\.js"></script>','',HTML)
def document(signed=False):
 me={'user':{'id':'999','name':'Tester'} if signed else None,'guilds':[{'id':'123','name':'Test Cricket Workspace'}] if signed else [],'admin':signed}
 return HTML.replace('</body>','<script>window.fetch=async(path)=>new Response(JSON.stringify(path.startsWith("/api/snapshot")?'+json.dumps(fixture)+':'+json.dumps(me)+'));</script><script>'+(SITE/'fx.js').read_text()+'</script><script>'+(SITE/'app.js').read_text().replace('/logo.png',LOGO)+'</script></body>')
with sync_playwright() as p:
 b=p.chromium.launch(executable_path=os.getenv('GM_CHROMIUM_PATH') or shutil.which('chromium') or p.chromium.executable_path,headless=True,args=['--no-sandbox','--disable-dev-shm-usage','--disable-gpu'])
 for width,height in [(1440,900),(390,844),(320,740),(768,1024)]:
  page=b.new_page(viewport={'width':width,'height':height},has_touch=width<500,device_scale_factor=1,reduced_motion='reduce');errors=[];page.on('pageerror',lambda e:errors.append(str(e)));page.set_default_timeout(6000);page.set_content(document(True),wait_until='domcontentloaded');page.wait_for_selector('#studioMetric');page.wait_for_timeout(100)
  def check(label):
   assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),(width,label,'overflow')
  def nav(label):
   page.locator('#quickLaunch').click();page.locator('#quickInput').fill(label);page.locator(f'#quickResults [data-page="{label}"]').click();page.wait_for_function('(label)=>document.querySelector("#heading").textContent===label',arg=label);check(label)
  check('overview');assert page.locator('.studioColumn').count()==5;page.locator('#studioMetric').select_option('wickets');assert page.locator('.studioPlotLegend b').first.inner_text()=='5';page.locator('#studioAngle').fill('15');assert '15deg' in page.locator('#studioChartBody').get_attribute('style')
  if width in [1440,390]:
   page.evaluate('scrollTo(0,0)');page.locator('#studioAngle').blur();page.screenshot(path=str(Path(os.getenv('GM_TEST_ARTIFACTS',tempfile.gettempdir())) / f'googli-v11-overview-{width}.png'),animations='disabled')
  nav('My Career');page.locator('#careerPlayer').select_option('1');assert 'Player 2' in page.locator('#careerBody').inner_text();assert page.locator('.dnaItem').count()==4;assert page.locator('#exportPlayer').is_visible()
  if width in [1440,390]:page.screenshot(path=str(Path(os.getenv('GM_TEST_ARTIFACTS',tempfile.gettempdir())) / f'googli-v11-career-{width}.png'),animations='disabled',full_page=True)
  if width==1440:
   with page.expect_download() as dl:page.locator('#exportPlayer').click()
   assert dl.value.suggested_filename=='googli-player-card.png'
  nav('Records');assert page.locator('.recordBig').count()==4
  nav('Scout');page.locator('#minRuns').fill('100');assert page.locator('#scoutResults tbody tr').count()==2
  nav('Squad Builder');page.locator('#squadPicker input').nth(0).check();page.locator('#squadPicker input').nth(1).check();assert '2/11 selected' in page.locator('#squadSummary').inner_text();page.locator('#clearSquad').click();assert '0/11 selected' in page.locator('#squadSummary').inner_text()
  nav('Calendar');assert page.locator('.fixtureTimeline article').count()==1;page.locator('#fixtureSearch').fill('no match');assert page.locator('.fixtureTimeline article').count()==0
  nav('Rivalries');assert page.locator('.fixtureTimeline article').count()==1
  nav('Season Recap');page.locator('#recapPlayer').select_option('4');assert page.locator('.recapScore b').inner_text()=='165'
  nav('Analytics');page.locator('#multiCompare select').nth(0).select_option('0');page.locator('#multiCompare select').nth(1).select_option('1');page.locator('#multiCompare select').nth(2).select_option('2');page.locator('#multiCompare select').nth(3).select_option('3');assert page.locator('#multiResult th').count()==5
  page.locator('#competition').select_option('side');nav('Records');assert 'Player 7' in page.locator('#view').inner_text();assert 'Player 1' not in page.locator('#view').inner_text();assert not errors,(width,errors)
  print(f'PASS {width}: 3D plot, 7 new tools, comparison, navigation, competition isolation, no overflow or JS errors',flush=True);page.close()
 b.close()
