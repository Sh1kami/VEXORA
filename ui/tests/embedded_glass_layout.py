"""Synthetic UI regression: no real game data, capture, or Windows interaction."""
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from http.server import ThreadingHTTPServer
import os
from playwright.sync_api import sync_playwright, expect
from embedded_preferences import Parent, ORIGIN, connect, embedded_child, api, Core, Config

def check(frame, embedded, page):
    shell=frame.locator('.app-shell')
    expect(shell).to_be_visible()
    assert shell.evaluate("(e)=>getComputedStyle(e).backgroundColor === 'rgba(0, 0, 0, 0)'") == embedded
    assert shell.evaluate("(e)=>getComputedStyle(document.documentElement).backgroundColor === 'rgba(0, 0, 0, 0)'") == embedded
    assert shell.evaluate("(e)=>document.documentElement.scrollWidth <= innerWidth")
    assert shell.evaluate("(e)=>getComputedStyle(document.documentElement).scrollbarWidth==='none'")
    sidebar=frame.locator('.sidebar')
    if page.viewport_size['width']<=890:
        frame.get_by_role('button',name='Меню',exact=True).click()
    expect(sidebar).to_be_visible()
    nav=sidebar.get_by_role('navigation',name='Разделы')
    assert nav.evaluate("(e)=>e.scrollWidth <= e.clientWidth")
    assert nav.evaluate("(e)=>getComputedStyle(e).scrollbarWidth==='none'")
    assert sidebar.evaluate("(e)=>e.scrollWidth <= e.clientWidth")
    # The rounded surface bounds its footer and the separate scrollable nav.
    assert sidebar.evaluate("""e=>{const r=e.getBoundingClientRect(),f=e.querySelector('.sidebar-footer').getBoundingClientRect(),n=e.querySelector('nav').getBoundingClientRect();return f.top>=n.bottom-1&&f.bottom<r.bottom&&n.bottom<r.bottom}""")
    settings=nav.get_by_role('button',name='Настройки')
    settings.focus()
    expect(settings).to_be_in_viewport()
    assert nav.evaluate("(e)=>e.querySelector('button:last-child').getBoundingClientRect().bottom <= e.getBoundingClientRect().bottom+1")
    if nav.evaluate("(e)=>e.scrollHeight>e.clientHeight"):
       nav.evaluate("(e)=>e.scrollTop=0")
       nav.hover(); page.mouse.wheel(0,400)
       page.wait_for_timeout(150)
       assert nav.evaluate("(e)=>e.scrollTop>0")
    settings.click()
    expect(frame.get_by_role('heading',name='Настройки',exact=True)).to_be_visible()
    assert shell.evaluate("(e)=>document.documentElement.scrollWidth <= innerWidth")

def run(browser, base):
    parent=ThreadingHTTPServer(('127.0.0.1',1420),Parent)
    Thread(target=parent.serve_forever,daemon=True).start()
    try:
        with embedded_child(base,1) as (url,token):
            api(url,token=token,body={'onboarding_completed':True,'interface_mode':'advanced'})
            for width,height,dpi in [(1280,780,1),(1024,624,1.25),(853,520,1.5),(390,680,2)]:
                ctx=browser.new_context(viewport={'width':width,'height':height},device_scale_factor=dpi)
                page=ctx.new_page()
                frame=connect(page,url,token)
                # Synthetic desktop backing in the parent; no screenshot/capture API.
                page.evaluate("document.documentElement.style.colorScheme='dark';document.body.style.background='linear-gradient(125deg,#101820 30%,#733d38 60%,#30546c)'")
                page.wait_for_timeout(400)
                expect(frame.locator('h1')).to_contain_text('Рынок')
                if width==1280:
                    page.screenshot(path=base/'vexora-embedded-glass.png')
                    from PIL import Image
                    im=Image.open(base/'vexora-embedded-glass.png').convert('RGB')
                    # Uncovered margin in child must reveal the parent's color.
                    px=im.getpixel((790,30))
                    assert px[0]>px[2], px
                check(frame,True,page)
                ctx.close()
                print(f'embedded {width}x{height} @{dpi} passed',flush=True)
        cfg=replace(Config.from_env(),db_path=base/'standalone.sqlite3',api_token='',demo=False,telegram_configured=False,start_monitor=False)
        core=Core(cfg,0); core.start()
        try:
            api(core.url,body={'onboarding_completed':True,'interface_mode':'advanced'})
            ctx=browser.new_context(viewport={'width':1024,'height':624},device_scale_factor=1.25)
            page=ctx.new_page(); page.goto(core.url+'/')
            expect(page.locator('h1')).to_contain_text('Рынок')
            page.screenshot(path=base/'vexora-standalone-glass.png')
            check(page,False,page)
            ctx.close()
            print('standalone passed',flush=True)
        finally:core.stop()
    finally:parent.shutdown();parent.server_close()
if __name__=='__main__':
    with TemporaryDirectory(prefix='vexora-layout-') as folder,sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.getenv('VEXORA_CHROMIUM_EXECUTABLE') or pw.chromium.executable_path,args=['--no-sandbox','--disable-gpu','--disable-dev-shm-usage'])
        try:run(browser,Path(folder))
        finally:browser.close()
