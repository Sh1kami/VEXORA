"""Real desktop core and Svelte UI; fake personal Bot API + credentials storage.
Run from repository root after `cd ui && npm run build`; no real bot or sends.
"""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import sync_playwright,expect
import httpx

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'tests'))
from desktop.launcher import Core
from vexora.app import create_app
from vexora.config import Config
from vexora.telegram_local import LocalTelegramService
from test_telegram_api import MemoryStore,FakeTransport,MockPixels,MockOCR,TOKEN,USER


def run(browser):
    with TemporaryDirectory() as tmp:
        db=Path(tmp)/'test.sqlite3';fake=FakeTransport();store=MemoryStore()
        svc=LocalTelegramService(Path(tmp)/'private',transport=fake,storage=store)
        cfg=Config(db,start_monitor=False)
        with patch('desktop.launcher.create_app',side_effect=lambda config:create_app(config,telegram_service=svc,screen_provider_factory=MockPixels,screen_ocr_factory=MockOCR)):
            core=Core(cfg,0)
        core.start()
        page=browser.new_page(viewport={'width':1280,'height':820},device_scale_factor=1,reduced_motion='reduce')
        page.set_default_timeout(12000);errors=[];response_errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('response',lambda r:response_errors.append(f'{r.status} {r.url}') if r.status>=400 else None)
        out=Path(os.environ['VEXORA_TELEGRAM_SCREENSHOTS']) if os.environ.get('VEXORA_TELEGRAM_SCREENSHOTS') else None
        def shot(name):
            if out is None:return
            out.mkdir(parents=True,exist_ok=True)
            size=page.viewport_size
            if size["width"]>=1024:
                page.set_viewport_size({"width":size["width"],"height":max(1000,page.evaluate("document.documentElement.scrollHeight"))})
                page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
                page.wait_for_timeout(150)
            page.screenshot(path=out/name,animations="disabled")
            page.set_viewport_size(size)
        def dock_clear(selector):
            page.evaluate("window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'})")
            page.wait_for_timeout(250)
            assert page.evaluate("selector=>{const target=document.querySelector(selector),dock=document.querySelector('.bottom-dock');return target.getBoundingClientRect().bottom<=dock.getBoundingClientRect().top-8;}",selector),selector
            page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
        try:
            with httpx.Client(base_url=core.url,trust_env=False) as c:
                assert c.post('/api/import',json={'kind':'catalog','records':[{'server':'Phoenix','item_id':'jacket','name':'Тестовая куртка','category':'Демонстрация'}]}).is_success
                assert c.put('/api/watchlist/jacket',json={'target_price':50000,'min_discount_pct':15}).is_success
            page.goto(core.url+'/',wait_until='networkidle')
            expect(page.get_by_role('heading',name='Добро пожаловать')).to_be_visible()
            page.get_by_role('button',name='Начать работу').click()
            expect(page.get_by_role('heading',name='Рынок в фокусе.')).to_be_visible()
            page.get_by_role('button',name='Настройка Telegram').click()
            expect(page.get_by_role('heading',name='Подключение Telegram')).to_be_visible()
            expect(page.get_by_text('Не подключён',exact=True)).to_be_visible()
            expect(page.get_by_text('Тестовая куртка',exact=True)).to_be_visible()
            expect(page.get_by_text('@BotFather',exact=True)).to_be_visible()
            dock_clear('.telegram-explainer');shot('01-telegram-setup.png')
            token=page.get_by_label('Токен BotFather')
            expect(token).to_have_attribute('type','password');token.fill(TOKEN)
            page.get_by_role('button',name='Проверить токен').click()
            expect(page.get_by_text('Подтвердите личный чат',exact=True)).to_be_visible()
            assert TOKEN not in page.content();assert TOKEN not in page.evaluate('JSON.stringify(localStorage)+JSON.stringify(sessionStorage)')
            command=page.locator('.pair-command code').inner_text();assert command.startswith('/start ')
            fake.receive(command)
            page.get_by_role('button',name='Проверить привязку').click()
            expect(page.get_by_text('Проверенный личный чат',exact=True)).to_be_visible()
            expect(page.get_by_role('checkbox',name='Включить уведомления Telegram')).not_to_be_checked()
            assert not fake.sent
            page.get_by_role('button',name='Отправить тестовое сообщение').click()
            expect(page.get_by_text('Тестовое сообщение отправлено в привязанный личный чат.',exact=True)).to_be_visible()
            assert len(fake.sent)==1 and fake.sent[0]['chat_id']==USER
            page.get_by_role('checkbox',name='Включить уведомления Telegram').check()
            expect(page.get_by_text('Уведомления включены',exact=True)).to_be_visible()
            page.get_by_role('checkbox',name='Уведомления о пассивных наблюдениях экрана').check()
            expect(page.get_by_text('Разрешены отдельные уведомления о пассивных наблюдениях экрана.',exact=True)).to_be_visible()
            page.get_by_role('checkbox',name='Уведомления о пассивных наблюдениях экрана').uncheck()
            page.reload(wait_until='networkidle')
            expect(page.get_by_role('checkbox',name='Включить уведомления Telegram')).to_be_checked()
            expect(page.get_by_role('checkbox',name='Уведомления о пассивных наблюдениях экрана')).not_to_be_checked()
            dock_clear('.telegram-explainer');shot('02-telegram-connected.png')
            page.get_by_role('button',name='Настроить монитор экрана').click()
            expect(page.get_by_role('heading',name='Наблюдение за маркетплейсом')).to_be_visible()
            expect(page.get_by_role('button',name='Начать наблюдение')).to_be_disabled()
            expect(page.get_by_text('Риск санкций со стороны игры не исключён.',exact=False)).to_be_visible()
            dock_clear('.screen-card');shot('05-screen-monitor-setup.png')
            page.get_by_role('navigation',name='Быстрая навигация').get_by_role('button',name='Настройки').click()
            page.get_by_role('button',name='Настройка Telegram').click()
            expect(page.get_by_role('heading',name='Подключение Telegram')).to_be_visible()
            page.get_by_role('button',name='Расширенный',exact=True).click()
            nav=page.get_by_role('navigation',name='Разделы')
            expect(nav.get_by_role('button',name='Telegram',exact=True)).to_be_visible()
            shot('03-telegram-advanced.png')
            page.get_by_role('button',name='Простой',exact=True).click()
            page.set_viewport_size({'width':390,'height':844});page.wait_for_timeout(500)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            dock_clear('.telegram-explainer');shot('04-telegram-mobile.png')
            page.evaluate("window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'})");page.wait_for_timeout(200)
            shot('06-telegram-mobile-bottom.png')
            page.set_viewport_size({'width':1280,'height':820})
            page.get_by_role('button',name='Удалить привязку').click()
            expect(page.get_by_text('Удалить токен и привязку этого компьютера?',exact=False)).to_be_visible()
            page.get_by_role('button',name='Удалить локально').click()
            expect(page.get_by_role('button',name='Проверить токен')).to_be_visible()
            assert store.value is None
            assert not errors,errors;assert not response_errors,response_errors
            print('PASS: real Telegram settings UI, fake HTTPS-only bot pairing/test/alerts/delete, masked token/storage, favorites, reload, advanced and mobile',flush=True)
        finally:page.close();core.stop()


if __name__=='__main__':
    with sync_playwright() as pw:
        binary=os.environ.get('VEXORA_CHROMIUM_EXECUTABLE')
        options={'executable_path':binary,'args':['--no-sandbox','--disable-gpu','--disable-dev-shm-usage']} if binary else {}
        browser=pw.chromium.launch(**options)
        try:run(browser)
        finally:browser.close()
