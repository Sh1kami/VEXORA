"""Actual local core + user-driven review; synthetic screenshots and observations."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import build_opener,ProxyHandler
import json,os,sqlite3,sys
from playwright.sync_api import sync_playwright,expect
ROOT=Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT))
from desktop.launcher import Core
from vexora.config import Config
OPENER=build_opener(ProxyHandler({}))

def screenshot(page,name):
    if os.getenv("VEXORA_UI_SCREENSHOTS")=="1":
        target=ROOT/"ui"/"screenshots";target.mkdir(exist_ok=True)
        page.screenshot(path=target/name,full_page=True,animations="disabled")

def scenario(browser,folder):
    db=folder/"snapshot.sqlite3"
    core=Core(replace(Config.from_env(),db_path=db,api_token="",demo=False,start_monitor=False,telegram_configured=False),0)
    core.start()
    page=browser.new_page(viewport={"width":1280,"height":820})
    errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
    try:
        page.goto(core.url+"/")
        page.get_by_role("button",name="Начать работу").click()
        page.get_by_role("button",name="Открыть каталог").click()
        page.get_by_role("button",name="Снимок рынка").click()
        dialog=page.get_by_role("dialog")
        expect(dialog.get_by_role("heading",name="Снимок рынка")).to_be_visible()
        raw="Бронежилет — $12 000\nЧасы | 250 000 $\nБронежилет — $12 000\nЦена: неизвестна"
        dialog.get_by_label("Текст объявления").fill(raw)
        dialog.get_by_role("button",name="Разобрать текст").click()
        expect(dialog.locator(".capture-row")).to_have_count(2)
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]==0
        expect(dialog.get_by_role("button",name="Подтвердить 0 наблюдений")).to_be_disabled()
        dialog.get_by_role("checkbox",name="Строка 1 проверена").check()
        dialog.get_by_role("checkbox",name="Строка 2 проверена").check()
        dialog.get_by_role("button",name="Указать текущее время").click()
        expect(dialog.get_by_role("button",name="Подтвердить 2 наблюдений")).to_be_disabled()
        dialog.get_by_role("checkbox",name="Я сверил выбранные строки",exact=False).check()
        screenshot(page,"ocr-review.png")
        dialog.get_by_role("button",name="Подтвердить 2 наблюдений").click()
        expect(dialog.get_by_text("Сохранено наблюдений: 2",exact=False)).to_be_visible()
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]==2
            assert conn.execute("SELECT COUNT(*) FROM historical_sales").fetchone()[0]==0
        dialog.get_by_label("Текст объявления").fill(raw)
        dialog.get_by_role("button",name="Разобрать текст").click()
        expect(dialog.get_by_text("Такой снимок или текст уже был импортирован",exact=False)).to_be_visible()
        # Optional actual local image OCR, without downloading any OCR model.
        with OPENER.open(core.url+"/api/ocr/capabilities") as reply:caps=json.load(reply)
        if caps["image"]:
            from PIL import Image,ImageDraw,ImageFont
            font_choices=[Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/"arial.ttf",
                          Path(os.environ.get("WINDIR",r"C:\Windows"))/"Fonts"/"segoeui.ttf",
                          Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
            font_path=next((f for f in font_choices if f.is_file()),None)
            if font_path:
                font=ImageFont.truetype(str(font_path),54)
                image=Image.new("RGB",(1250,160),"white")
                name="Тестовая куртка" if "rus" in caps["languages"] else "Synthetic Jacket"
                ImageDraw.Draw(image).text((40,25),name+" — $34 000",font=font,fill="black")
                shot=folder/"synthetic.png";image.save(shot)
                dialog.get_by_role("button",name="Выбрать снимок").click()
                dialog.get_by_label("Выбрать сохранённый снимок").set_input_files(shot)
                dialog.get_by_role("button",name="Распознать локально").click()
                expect(dialog.locator(".capture-row")).to_have_count(1,timeout=35000)
                assert dialog.get_by_role("spinbutton",name="Цена за единицу").input_value()=="34000"
                screenshot(page,"ocr-local-image.png")
                dialog.get_by_role("checkbox",name="Строка 1 проверена").check()
                dialog.get_by_role("button",name="Указать текущее время").click()
                dialog.get_by_role("checkbox",name="Я сверил выбранные строки",exact=False).check()
                dialog.get_by_role("button",name="Подтвердить 1 наблюдений").click()
                expect(dialog.get_by_text("Сохранено наблюдений: 1",exact=False)).to_be_visible()
                with closing(sqlite3.connect(db)) as conn:
                    assert conn.execute("SELECT count(*) FROM listings WHERE source='manual:screenshot-ocr' AND active=0").fetchone()==(1,)
        page.get_by_role("button",name="Закрыть окно").click()
        page.get_by_role("button",name="Расширенный",exact=True).click()
        page.get_by_role("button",name="Аналитика: Бронежилет").click()
        expect(page.get_by_role("button",name="Наблюдения",exact=True)).to_have_attribute("aria-pressed","true")
        expect(page.get_by_role("img",name="График наблюдений объявлений")).to_be_visible()
        expect(page.get_by_text("Ручной текст",exact=True)).to_be_visible()
        expect(page.get_by_text("История виденных цен",exact=False)).to_be_visible()
        screenshot(page,"ocr-observations.png")
        assert not errors, errors
        print("PASS explicit review, local text and optional image OCR, duplicate, separate observations graph",flush=True)
    finally:page.close();core.stop()

if __name__=="__main__":
    with TemporaryDirectory(prefix="vexora-capture-") as tmp,sync_playwright() as pw:
        binary=os.getenv("VEXORA_CHROMIUM_EXECUTABLE")
        opts={"executable_path":binary,"args":["--no-sandbox","--disable-gpu","--disable-dev-shm-usage"]} if binary else {}
        browser=pw.chromium.launch(**opts)
        try:scenario(browser,Path(tmp))
        finally:browser.close()
