"""Mock native status on Linux. No capture, input, game or desktop notification."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import os
from playwright.sync_api import sync_playwright, expect
from embedded_preferences import api, Core, Config
with TemporaryDirectory(prefix="vexora-monitor-") as folder,sync_playwright() as pw:
    cfg=replace(Config.from_env(),db_path=Path(folder)/"test.db",api_token="",demo=False,start_monitor=False)
    core=Core(cfg,0);core.start()
    browser=pw.chromium.launch(executable_path=os.getenv("VEXORA_CHROMIUM_EXECUTABLE") or pw.chromium.executable_path,args=["--no-sandbox","--disable-gpu"])
    try:
        api(core.url,body={"interface_mode":"advanced","onboarding_completed":True})
        page=browser.new_page(viewport={"width":1024,"height":700})
        posts=[];running=[False];armed=[False]
        def fake(route):
            path=route.request.url
            if path.endswith("/start"):
                posts.append(route.request.post_data_json)
                running[0]=True
            elif path.endswith("/stop"):running[0]=False
            elif path.endswith("/hotkeys"):
                armed[0]=route.request.method=="POST"
            if path.endswith("/windows"):
                route.fulfill(json={"titles":["Majestic RP","Not a game title"]});return
            route.fulfill(json={"state":"running" if running[0] else "off","running":running[0],"supported":True,"local_alerts_supported":True,"hotkeys_supported":True,"hotkeys_enabled":armed[0]})
        page.route("**/api/screen-monitor/**",fake)
        page.goto(core.url+"/")
        page.get_by_role("button",name="Монитор экрана",exact=True).click()
        start=page.get_by_role("button",name="Начать наблюдение")
        expect(start).to_be_disabled()
        arm=page.get_by_role("button",name="Включить горячие клавиши")
        expect(arm).to_be_disabled()
        page.get_by_role("button",name="Найти открытое игровое окно").click()
        expect(page.get_by_label("Игра или клиент")).to_have_value("Majestic RP")
        assert "Not a game title" not in page.locator(".screen-card").inner_text()
        page.get_by_text("3. Настроить области считывания",exact=False).click()
        page.get_by_label("Как выглядит открытый экран рынка").select_option("unit_table")
        expect(page.get_by_text("Выберите только две соседние колонки",exact=False)).to_be_visible()
        page.get_by_role("checkbox",name="Я настроил участки",exact=False).check()
        page.get_by_role("checkbox",name="Разрешаю локальное считывание",exact=False).check()
        expect(start).to_be_enabled()
        page.get_by_label("Ширина",exact=True).first.fill("4000")
        expect(start).to_be_disabled()
        assert not posts
        page.get_by_label("Ширина",exact=True).first.fill("400")
        page.get_by_role("checkbox",name="Я настроил участки",exact=False).check()
        page.get_by_role("checkbox",name="Разрешаю локальное считывание",exact=False).check()
        page.get_by_role("checkbox",name="Показывать системные уведомления Windows",exact=False).check()
        start.click()
        expect(page.get_by_role("button",name="Остановить")).to_be_enabled()
        assert posts[0]["title"]=="Majestic RP" and posts[0]["confirmed"] is True and posts[0]["local_alerts"] is True and posts[0]["quote_mode"]=="unit_table"
        page.get_by_role("button",name="Остановить").click()
        expect(start).to_be_enabled()
        arm.click()
        expect(page.get_by_role("button",name="Отключить горячие клавиши")).to_be_enabled()
        expect(page.get_by_label("Игра или клиент")).to_be_disabled()
        page.get_by_role("button",name="Отключить горячие клавиши").click()
        expect(page.get_by_label("Игра или клиент")).to_be_enabled()
        print("PASS simulated game picker, opt-in, invalid ROI, explicit local popup, start/stop")
    finally:browser.close();core.stop()
