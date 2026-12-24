"""Verify durable UI preferences across actual isolated core restarts and origins."""
from contextlib import contextmanager
from dataclasses import replace
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import build_opener, ProxyHandler, Request
import json, os, secrets, socket, subprocess, sys, threading, time
from playwright.sync_api import sync_playwright, expect
ROOT=Path(__file__).resolve().parents[2]; sys.path.insert(0,str(ROOT))
from desktop.launcher import Core
from vexora.config import Config
OPENER=build_opener(ProxyHandler({}))
ORIGIN='http://127.0.0.1:1420'

def api(url, path='settings', token='', body=None):
 headers={'Authorization':'Bearer '+token} if token else {}
 data=None if body is None else json.dumps(body).encode()
 if data: headers['Content-Type']='application/json'
 with OPENER.open(Request(url.rstrip('/')+'/api/'+path,data=data,headers=headers,method='GET' if body is None else 'PATCH'),timeout=4) as res: return json.load(res)

def until(fn,seconds=8):
 deadline=time.monotonic()+seconds
 while time.monotonic()<deadline:
  result=fn()
  if result:return result
  time.sleep(.1)
 raise AssertionError('Timed out waiting for durable state')

@contextmanager
def embedded_child(base,index):
 session=base/f'session-{index}';session.mkdir()
 ready,stop=session/'ready.json',session/'stop'
 token=secrets.token_urlsafe(32)
 env={k:v for k,v in os.environ.items() if not k.startswith('VEXORA_')}
 env.update(VEXORA_DATA_DIR=str(base/'data'), VEXORA_API_TOKEN=token,VEXORA_EMBED_PARENT_ORIGIN=ORIGIN,VEXORA_EMBED_PARENT_PID=str(os.getpid()),PYTHONDONTWRITEBYTECODE='1')
 child=subprocess.Popen([sys.executable,'-m','desktop.launcher','--embedded-core','--ready-file',str(ready),'--stop-file',str(stop)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 try:
  until(lambda:ready.is_file(),20)
  assert child.poll() is None
  url=json.loads(ready.read_text())['url']
  yield url,token
 finally:
  stop.touch(exist_ok=True)
  try: child.wait(12)
  except subprocess.TimeoutExpired: child.kill();child.wait(5);raise AssertionError('child failed graceful stop')
  assert child.returncode==0, child.returncode

class Parent(BaseHTTPRequestHandler):
 def do_GET(self):
  data=b'<!doctype html><meta charset=utf-8><style>html,body{margin:0;width:100%;height:100%}iframe{border:0;width:100%;height:100%}</style><iframe title="VEXORA" sandbox="allow-scripts allow-same-origin allow-forms allow-downloads" referrerpolicy="no-referrer"></iframe>'
  self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(data)
 def log_message(self,*args): pass

def connect(page,url,token):
 page.goto(ORIGIN+'/')
 page.evaluate('''({url,token})=>{const f=document.querySelector('iframe'),target=new URL(url).origin;window.addEventListener('message',e=>{if(e.origin===target&&e.source===f.contentWindow&&e.data?.type==='vexora:ready'&&e.data.protocol===1)f.contentWindow.postMessage({type:'vexora:auth',protocol:1,token},target)});f.src=url}''',{'url':url,'token':token})
 frame=page.frame_locator('iframe[title="VEXORA"]')
 expect(frame.locator('.app-shell')).to_be_visible(timeout=16000)
 return frame

def embedded_test(browser,base):
 server=ThreadingHTTPServer(('127.0.0.1',1420),Parent); t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
 context=browser.new_context(viewport={'width':1280,'height':820},accept_downloads=True)
 page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
 reserve=None
 try:
  with embedded_child(base,1) as (first,token):
   frame=connect(page,first,token)
   dialog=frame.get_by_role('dialog')
   expect(dialog.get_by_role('heading', name='Добро пожаловать')).to_be_visible()
   dialog.get_by_role('button',name='Расширенный',exact=False).click()
   dialog.get_by_role('button',name='Начать работу').click()
   expect(dialog).not_to_be_visible()
   frame.get_by_role('navigation',name='Разделы').get_by_role('button',name='Настройки').click()
   # Exact parent may suppress embedded decoration temporarily. A forged
   # child/self or malformed message cannot change the effective state.
   shell=frame.locator('.app-shell')
   expect(shell).to_have_attribute('data-fx','on')
   shell.evaluate("(el)=>window.postMessage({type:'vexora:host-appearance',protocol:1,visual_fx:false},location.origin)")
   page.wait_for_timeout(150)
   expect(shell).to_have_attribute('data-fx','on')
   def host_fx(value):
    page.evaluate("v=>{const f=document.querySelector('iframe');f.contentWindow.postMessage({type:'vexora:host-appearance',protocol:1,visual_fx:v},new URL(f.src).origin)}",value)
   host_fx(False)
   expect(shell).to_have_attribute('data-fx','off')
   expect(shell).to_have_attribute('data-local-fx','on')
   assert api(first,token=token)['visual_fx'] is True
   expect(frame.locator('.lg-pane').first).to_be_attached()
   host_fx(True)
   expect(shell).to_have_attribute('data-fx','on')
   frame.get_by_role('button',name='Лагуна').click()
   expect(frame.locator('.lg-pane').first).to_be_attached(timeout=6000)
   opacity=frame.get_by_role('slider',name='Непрозрачность стекла')
   opacity.focus(); opacity.press('Home'); opacity.press('ArrowRight')
   blur=frame.get_by_role('slider',name='Размытие стекла')
   blur.focus(); blur.press('End')
   frame.get_by_role('checkbox',name='Мягкая подсветка при движении курсора').uncheck()
   frame.get_by_role('checkbox',name='Эффекты интерфейса').uncheck()
   expect(frame.locator('.app-shell')).to_have_attribute('data-fx','off')
   host_fx(True)
   expect(shell).to_have_attribute('data-fx','off')
   expect(shell).to_have_attribute('data-local-fx','off')
   expect(frame.locator('.lg-pane').first).to_be_attached()
   frame.get_by_label('Материал').select_option('minimal')
   expect(frame.locator('.lg-pane')).to_have_count(0)
   expect(opacity).to_be_disabled()
   expect(blur).to_be_disabled()
   until(lambda: all(api(first,token=token).get(k)==v for k,v in {'onboarding_completed':True,'interface_mode':'advanced','theme':'lagoon','optical':'minimal','ui_preferences_migrated':True,'glass_opacity':35,'glass_blur':100,'glass_glow':False,'visual_fx':False}.items()))
   with page.expect_download(timeout=12000) as downloading: frame.get_by_role('button',name='Экспорт в JSON').click()
   assert downloading.value.suggested_filename.endswith('.json')
  from urllib.parse import urlsplit
  reserve=socket.socket()
  try:reserve.bind(('127.0.0.1',urlsplit(first).port));reserve.listen(1)
  except OSError:reserve.close();reserve=None
  with embedded_child(base,2) as (second,token2):
   assert first!=second
   context.add_init_script('''if(window.parent!==window){localStorage.setItem('vexora.mode','simple');localStorage.setItem('vexora.theme','ice');localStorage.setItem('vexora.optical','standard');localStorage.removeItem('vexora.onboarding')}''')
   frame=connect(page,second,token2)
   expect(frame.locator('.app-shell')).to_have_attribute('data-theme','lagoon')
   expect(frame.locator('.app-shell')).to_have_attribute('data-optical','minimal')
   expect(frame.locator('.app-shell')).to_have_attribute('data-glass-opacity','35')
   expect(frame.locator('.app-shell')).to_have_attribute('data-glass-blur','100')
   expect(frame.locator('.app-shell')).to_have_attribute('data-glow','off')
   expect(frame.locator('.app-shell')).to_have_attribute('data-fx','off')
   expect(frame.get_by_role('navigation',name='Разделы')).to_be_visible()
   expect(frame.get_by_role('dialog')).not_to_be_visible()
   assert api(second,token=token2)['onboarding_completed'] is True
  assert not errors,errors
 finally:
  if reserve:reserve.close()
  context.close();server.shutdown();server.server_close();t.join(2)
 print('PASS embedded durable preferences, two processes and origins, stale localStorage ignored, no repeated onboarding, authenticated export',flush=True)

def standalone_legacy(browser,base):
 cfg=replace(Config.from_env(),db_path=base/'legacy.sqlite3',api_token='',demo=False,telegram_configured=False,start_monitor=False)
 core=Core(cfg,0);core.start();context=browser.new_context(viewport={'width':1280,'height':820})
 try:
  context.add_init_script('''localStorage.setItem('vexora.mode','advanced');localStorage.setItem('vexora.theme','lagoon');localStorage.setItem('vexora.optical','minimal');localStorage.setItem('vexora.onboarding','1')''')
  page=context.new_page();page.goto(core.url+'/')
  expect(page.locator('.app-shell')).to_have_attribute('data-theme','lagoon')
  expect(page.get_by_role('navigation',name='Разделы')).to_be_visible()
  expect(page.get_by_role('dialog')).not_to_be_visible()
  until(lambda: api(core.url).get('ui_preferences_migrated') is True)
  assert api(core.url)['onboarding_completed'] is True
  api(core.url,body={'theme':'ice','interface_mode':'simple','optical':'standard'})
  page.reload();expect(page.locator('.app-shell')).to_have_attribute('data-theme','ice')
  expect(page.locator('.app-shell')).to_have_attribute('data-optical','standard')
  expect(page.get_by_role('navigation',name='Быстрая навигация')).to_be_visible()
  expect(page.get_by_role('dialog')).not_to_be_visible()
  assert api(core.url)['theme']=='ice'
 finally:context.close();core.stop()
 print('PASS one-time standalone legacy migration, explicit durable defaults win stale cache',flush=True)

if __name__=='__main__':
 with TemporaryDirectory(prefix='vexora-durable-') as folder,sync_playwright() as pw:
  path=Path(folder);binary=os.getenv('VEXORA_CHROMIUM_EXECUTABLE');kwargs={'executable_path':binary,'args':['--no-sandbox','--disable-gpu','--disable-dev-shm-usage']} if binary else {}
  browser=pw.chromium.launch(**kwargs)
  try:embedded_test(browser,path);standalone_legacy(browser,path)
  finally:browser.close()
