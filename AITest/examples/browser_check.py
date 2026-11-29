from playwright.sync_api import sync_playwright
from subprocess import Popen,PIPE
from urllib.request import urlopen
import re,sys,json
from pathlib import Path
p=Popen([sys.executable,'main.py','preview','--port','0'],stdout=PIPE,stderr=PIPE,text=True)
try:
 line=p.stdout.readline();print(line.strip(),flush=True);port=int(re.search(r':(\d+)/',line).group(1));base=f'http://127.0.0.1:{port}'
 html=urlopen(base).read().decode();snap={m:json.load(urlopen(base+'/api/view?market='+m)) for m in ['spot','futures']};plot=urlopen(base+'/assets/plotly.min.js').read().decode()
 html=html.replace('<script src="/assets/plotly.min.js"></script>','')
 with sync_playwright() as pw:
  b=pw.chromium.launch(executable_path='/usr/bin/chromium',headless=True,args=['--no-sandbox']);page=b.new_page(viewport={'width':1440,'height':1100});page.set_default_timeout(5000);errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
  js=re.findall(r'<script>(.*?)</script>',html,re.S)[-1];html=re.sub(r'<script>.*?</script>','',html,flags=re.S)
  page.set_content(html);page.add_script_tag(content=plot);page.evaluate('(s)=>{window.fetch=async (url)=>({ok:true,json:async()=>s[url.includes("futures")?"futures":"spot"]})}',snap);page.add_script_tag(content=js)
  page.wait_for_function("document.querySelector('#candlesCount').textContent==='420'");page.wait_for_selector('#chart .main-svg');page.screenshot(path=str(Path('examples')/'browser_preview.png'),full_page=True);print('Spot rendered',flush=True)
  page.locator('.switch .slider').click();page.wait_for_function("document.querySelector('#legacyInfo').textContent.includes('сделок 21')")
  assert page.locator('#demoBalance').inner_text()=='—';assert page.locator('#leverageSlider').is_disabled() and page.locator('#resetDemoButton').is_disabled() and page.locator('#stopButton').is_disabled();print('Futures archive rendered, controls disabled',flush=True)
  page.locator('.switch .slider').click();page.wait_for_function("document.querySelector('#candlesCount').textContent==='420'");assert not errors;print('Spot restored; page errors: 0',flush=True);b.close()
finally:
 p.terminate();print('process exit:',p.wait(timeout=8),flush=True)
