"""Real glass rendering, accessibility and durable appearance via actual core.

Run after `npm --prefix ui run build`. Optional VEXORA_CHROMIUM_EXECUTABLE
and VEXORA_UI_SCREENSHOTS=1 (isolated production DB, no external services).
"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import sys
import time
from urllib.request import build_opener, ProxyHandler

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from desktop.launcher import Core
from vexora.config import Config

OPENER = build_opener(ProxyHandler({}))


def check_screenshot(page, name):
    if os.environ.get('VEXORA_UI_SCREENSHOTS') == '1':
        target = ROOT / 'ui' / 'screenshots'
        target.mkdir(exist_ok=True)
        page.screenshot(path=target / (name+'.png'), full_page=True, animations='disabled')


def preferences(core):
    with OPENER.open(core.url+'/api/settings', timeout=5) as reply:
        return json.load(reply)


def wait_preferences(core, values):
    until = time.monotonic()+8
    while time.monotonic()<until:
        current=preferences(core)
        if all(current.get(k)==v for k,v in values.items()):
            return
        time.sleep(.10)
    raise AssertionError('Glass preferences were not persisted')


def scenario(browser, folder):
    core = Core(replace(Config.from_env(),db_path=folder/'glass.sqlite3',api_token='',
                        telegram_configured=False,start_monitor=False,demo=False),0)
    core.start()
    page=browser.new_page(viewport={'width':1280,'height':820},device_scale_factor=1)
    errors=[]
    page.on('pageerror',lambda e: errors.append(str(e)))
    try:
        page.goto(core.url+'/')
        page.get_by_role('button',name='Начать работу').click()
        expect(page.get_by_role('dialog')).not_to_be_visible()
        shell=page.locator('.app-shell')
        expect(page.locator('.hero .lg-pane')).to_be_attached()
        assert 1<=page.locator('.lg-pane').count()<=4
        assert page.locator('.hero .lg-pane').evaluate("(el)=>getComputedStyle(el).pointerEvents==='none'")
        assert page.locator('.panel').first.evaluate("(el)=>getComputedStyle(el).opacity==='1'")
        page.locator('.hero').hover(position={'x':80,'y':60})
        page.wait_for_function("document.querySelector('.hero').style.getPropertyValue('--cursor-x') !== ''")
        check_screenshot(page,'glass-ice-simple')
        page.evaluate("""()=>{window.rippleCount=0;new MutationObserver(rs=>{for(const r of rs)for(const n of r.addedNodes)if(n instanceof Element&&(n.matches('.fx-ripple')||n.querySelector('.fx-ripple')))window.rippleCount++}).observe(document.querySelector('.app-shell'),{childList:true,subtree:true})}""")
        page.get_by_role('button',name='Расширенный',exact=True).click()
        page.wait_for_function("window.rippleCount > 0")
        expect(page.locator('.fx-ripple')).to_have_count(0,timeout=3000)
        nav=page.get_by_role('navigation',name='Разделы')
        nav.get_by_role('button',name='Настройки').click()
        page.get_by_role('button',name='Фиолетовый').click()
        expect(shell).to_have_attribute('data-theme','violet')
        opacity=page.get_by_role('slider',name='Непрозрачность стекла')
        blur=page.get_by_role('slider',name='Размытие стекла')
        opacity.focus();opacity.press('Home')
        blur.focus();blur.press('End')
        page.get_by_role('checkbox',name='Мягкая подсветка при движении курсора').uncheck()
        page.get_by_role('checkbox',name='Эффекты интерфейса').uncheck()
        expect(shell).to_have_attribute('data-fx','off')
        expect(page.locator('.lg-pane').first).to_be_attached()
        expect(page.get_by_role('checkbox',name='Мягкая подсветка при движении курсора')).to_be_disabled()
        page.wait_for_timeout(650)
        count=page.evaluate("window.rippleCount")
        page.get_by_role('button',name='Фиолетовый').click()
        page.wait_for_timeout(200)
        assert page.evaluate("window.rippleCount")==count
        values={'glass_opacity':30,'glass_blur':100,'glass_glow':False,'theme':'violet','visual_fx':False}
        wait_preferences(core,values)
        expect(shell).to_have_attribute('data-glow','off')
        expect(shell).to_have_attribute('data-glass-opacity','30')
        check_screenshot(page,'glass-violet-settings')
        page.reload()
        expect(shell).to_have_attribute('data-glass-opacity','30')
        expect(shell).to_have_attribute('data-glass-blur','100')
        expect(shell).to_have_attribute('data-glow','off')
        expect(shell).to_have_attribute('data-theme','violet')
        expect(shell).to_have_attribute('data-fx','off')
        check_screenshot(page,'glass-fx-off')
        page.get_by_label('Материал').select_option('minimal')
        expect(page.locator('.lg-pane')).to_have_count(0)
        assert page.locator('.panel').first.evaluate("(el)=>getComputedStyle(el).backdropFilter==='none'")
        expect(opacity).to_be_disabled()
        expect(blur).to_be_disabled()
        expect(shell).to_have_attribute('data-optical','minimal')
        check_screenshot(page,'glass-matte-settings')
        page.get_by_label('Материал').select_option('standard')
        expect(page.locator('.lg-pane').first).to_be_attached()
        page.emulate_media(reduced_motion='reduce')
        expect(page.locator('.lg-pane')).to_have_count(0)
        page.emulate_media(reduced_motion='no-preference')
        expect(page.locator('.lg-pane').first).to_be_attached()
        page.get_by_role('checkbox',name='Эффекты интерфейса').check()
        wait_preferences(core,{'visual_fx':True})
        page.get_by_role('button',name='Восстановить настройки стекла').click()
        wait_preferences(core,{'glass_opacity':55,'glass_blur':65,'glass_glow':True})
        nav.get_by_role('button',name='Главная').click()
        page.set_viewport_size({'width':1920,'height':1000})
        expect(page.locator('.hero .lg-pane')).to_be_attached()
        assert page.locator('.page').evaluate("(el)=>el.getBoundingClientRect().width>1400")
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        expect(page.get_by_text('Не подключены')).to_be_visible()
        check_screenshot(page,'glass-violet-wide')
        page.set_viewport_size({'width':420,'height':820})
        page.get_by_role('button',name='Простой',exact=True).first.click()
        expect(page.get_by_role('navigation',name='Быстрая навигация')).to_be_visible()
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
        check_screenshot(page,'glass-violet-compact')
        assert not errors, errors
        print('PASS real optical panes, bounded layers, actual settings, keyboard, reload, matte, reduced motion, wide and compact',flush=True)
    finally:
        page.close()
        core.stop()


if __name__=='__main__':
    with TemporaryDirectory(prefix='vexora-glass-') as folder,sync_playwright() as p:
        binary=os.environ.get('VEXORA_CHROMIUM_EXECUTABLE')
        kwargs={'executable_path':binary,'args':['--no-sandbox','--disable-gpu','--disable-dev-shm-usage']} if binary else {}
        browser=p.chromium.launch(**kwargs)
        try: scenario(browser,Path(folder))
        finally: browser.close()
