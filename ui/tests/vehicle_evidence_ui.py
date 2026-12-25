"""Synthetic vehicle-mode UI; no capture, game, user account or real OCR."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import os
from playwright.sync_api import sync_playwright, expect
from embedded_preferences import api, Core, Config

def cell(row,col,value):
    return dict(row=row,column=col,value=value,ocr_confidence=95 if value is not None else None,component_name=None)

def detail(kind,**data):
    return dict(kind=kind,preview_only=True,item_verified=False,market_comparison_eligible=False,
                confirmed_frames=2,observed_at="2026-12-25T12:30:00Z",**data)

def field(value):
    return dict(value=value,ocr_confidence=95 if value is not None else None)

condition=detail("visible_vehicle_condition",
    sections={
        "technical":[cell(1,i+1,v) for i,v in enumerate([4,3,3,None])],
        "equipment":[cell(1 if i<5 else 2,i+1 if i<5 else 1,v) for i,v in enumerate([True,False,True,True,False,False])],
        "condition":[cell(i//5+1,i%5+1,v) for i,v in enumerate([51,75,88,86,100,44,68,19,19,60])],
    },summary={"technical_known":3,"equipment_known":6,"condition_known":10,"equipment_yes":3,"equipment_no":3,
              "condition_min_percent":19,"condition_max_percent":100,"at_or_below_25_percent":[{"row":2,"column":3},{"row":2,"column":4}]})
tuning=detail("visible_vehicle_tuning",total_parts=field(1),wheel_parts=field(1),visible_label_prefix=field("FixtureBrand"),
    visible_model_fragment=field(None),label_truncated=True,model_verified=False)
prices=detail("visible_vehicle_prices",scrap_price=field(16700000),lot_ask=field(250000000),
    price_basis="visible_lot_ask_and_scrap_not_sales")
modes={"vehicle_condition":condition,"vehicle_tuning":tuning,"vehicle_prices":prices}

with TemporaryDirectory(prefix="vexora-vehicle-ui-") as folder,sync_playwright() as pw:
    cfg=replace(Config.from_env(),db_path=Path(folder)/"test.db",api_token="",demo=False,start_monitor=False)
    core=Core(cfg,0);core.start()
    browser=pw.chromium.launch(executable_path=os.getenv("VEXORA_CHROMIUM_EXECUTABLE") or pw.chromium.executable_path,
                               args=["--no-sandbox","--disable-gpu"])
    try:
        api(core.url,body={"interface_mode":"advanced","onboarding_completed":True})
        page=browser.new_page(viewport={"width":1024,"height":800})
        errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
        posts=[];running=False;current=None
        def fake(route):
            global running,current
            path=route.request.url
            if path.endswith("/start"):
                body=route.request.post_data_json
                posts.append(body)
                running=True;current=modes.get(body["quote_mode"])
            elif path.endswith("/stop"):running=False
            route.fulfill(json={"state":"running" if running else "off","running":running,"supported":True,
                "local_alerts_supported":True,"hotkeys_supported":True,"hotkeys_enabled":False,"vehicle_evidence":current})
        page.route("**/api/screen-monitor/**",fake)
        page.goto(core.url+"/")
        page.get_by_role("button",name="Монитор экрана",exact=True).click()
        start=page.get_by_role("button",name="Начать наблюдение")
        stop=page.get_by_role("button",name="Остановить")
        page.get_by_text("3. Настроить области считывания",exact=False).click()
        page.get_by_role("checkbox",name="Показывать системные уведомления Windows",exact=False).check()
        page.get_by_text("Всплывающая статистика продаж",exact=False).click()
        page.get_by_role("checkbox",name="Считывать только указанную всплывающую подсказку",exact=False).check()
        selector=page.get_by_label("Как выглядит открытый экран рынка")
        card=page.get_by_label("Последнее наблюдение автомобиля")
        def begin(mode):
            selector.select_option(mode)
            expect(start).to_be_disabled()
            expect(page.get_by_role("checkbox",name="Показывать системные уведомления Windows",exact=False)).to_have_count(0)
            expect(page.get_by_role("checkbox",name="Считывать только указанную всплывающую подсказку",exact=False)).to_have_count(0)
            page.get_by_role("checkbox",name="Я настроил участки",exact=False).check()
            page.get_by_role("checkbox",name="Разрешаю локальное считывание",exact=False).check()
            expect(start).to_be_enabled();start.click();expect(stop).to_be_enabled()
            assert posts[-1]["quote_mode"]==mode and posts[-1]["confirmed"] is True
            assert posts[-1]["local_alerts"] is False and posts[-1]["tooltip"] is None
            expect(card).to_be_visible()
        begin("vehicle_condition")
        expect(card.get_by_text("Технический тюнинг",exact=True)).to_be_visible()
        expect(card.get_by_text("Не распознано",exact=True)).to_be_visible()
        expect(card.get_by_text("19%",exact=True)).to_have_count(2)
        expect(card.get_by_text("оборудование 6/6",exact=False)).to_be_visible()
        expect(card.get_by_text("названия неподписанных значков неизвестны",exact=False)).to_be_visible()
        expect(card.get_by_text("не участвуют в расчёте выгоды",exact=False)).to_be_visible()
        output=os.getenv("VEXORA_VEHICLE_QA_OUTPUT")
        if output:card.screenshot(path=str(Path(output)/"vehicle-qa-condition.png"))
        stop.click();expect(start).to_be_enabled();expect(card).to_be_visible()
        begin("vehicle_tuning")
        expect(card.get_by_text("FixtureBrand",exact=True)).to_be_visible()
        expect(card.get_by_text("Точный модельный ID",exact=False)).to_be_visible()
        expect(card.get_by_text("Не распознано",exact=True)).to_be_visible()
        stop.click();expect(start).to_be_enabled()
        begin("vehicle_prices")
        expect(card.get_by_text("Цена свалки · как показано",exact=True)).to_be_visible()
        expect(card.get_by_text("Цена за лот · предложение",exact=True)).to_be_visible()
        expect(card.get_by_text("не означает завершённую продажу",exact=False)).to_be_visible()
        assert "$16700000" in "".join(card.inner_text().split())
        assert "$250000000" in "".join(card.inner_text().split())
        page.set_viewport_size({"width":390,"height":700});card.scroll_into_view_if_needed()
        assert card.evaluate("(e)=>e.scrollWidth<=e.clientWidth+1"),"vehicle card overflows mobile width"
        if output:card.screenshot(path=str(Path(output)/"vehicle-qa-prices-390.png"))
        stop.click()
        assert not errors,errors
        print("PASS vehicle modes: explicit calibration/consent, alert+tooltip disabled, unknown positional fields, truncated label and independent prices, stale preview, 390px layout")
    finally:browser.close();core.stop()
