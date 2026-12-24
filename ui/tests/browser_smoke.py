"""Run against the actual VEXORA core and built UI, using isolated databases.

Run from project root: python ui/tests/browser_smoke.py
Optional: VEXORA_CHROMIUM_EXECUTABLE=/path/chromium, VEXORA_UI_SCREENSHOTS=1.
Install playwright and its chromium first: python -m pip install playwright;
python -m playwright install chromium.
"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import sys

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from desktop.launcher import Core
from vexora.config import Config

SS = ROOT / "ui" / "screenshots"


def screenshot(page, file_name):
    if os.environ.get("VEXORA_UI_SCREENSHOTS") == "1":
        SS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=SS / file_name, full_page=True, animations="disabled")


def scenario(browser, directory, demo):
    cfg = replace(Config.from_env(), db_path=Path(directory) / f"{demo}.sqlite3", api_token="",
                  demo=demo, telegram_configured=False, start_monitor=False)
    core = Core(cfg, 0)
    core.start()
    page = browser.new_page(viewport={"width": 1280, "height": 820}, device_scale_factor=1)
    page.set_default_timeout(6500)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    try:
        page.goto(core.url + "/", wait_until="networkidle")
        expect(page.get_by_role("heading", name="Добро пожаловать")).to_be_visible()
        screenshot(page, f"{'demo' if demo else 'production'}-onboarding.png")
        page.get_by_role("button", name="Начать работу").click()
        expect(page.get_by_role("heading", name="Рынок в фокусе.")).to_be_visible()
        expect(page.get_by_role("dialog")).not_to_be_visible()
        if not demo:
            expect(page.get_by_text("Live-объявления")).to_be_visible()
            expect(page.get_by_text("Не подключены")).to_be_visible()
            screenshot(page, "production-dashboard.png")
            page.get_by_role("button", name="Открыть каталог").click()
            expect(page.get_by_text("Каталог пока пуст")).to_be_visible()
            page.get_by_role("button", name="Импортировать каталог").click()
            page.get_by_role("textbox", name="Или вставить CSV / JSON").fill(
                "server,item_id,name,category\nPhoenix,smoke-car,Тестовый автомобиль,Автомобили\n"
            )
            page.get_by_role("button", name="Импортировать", exact=True).click()
            expect(page.get_by_text("Импорт выполнен", exact=False)).to_be_visible()
            page.get_by_role("button", name="Закрыть окно").click()
            expect(page.get_by_text("Тестовый автомобиль", exact=True)).to_be_visible()
            page.get_by_role("button", name="В избранное: Тестовый автомобиль").click()
            expect(page.get_by_role("button", name="Убрать из избранного: Тестовый автомобиль")).to_be_visible()
            page.get_by_role("navigation", name="Быстрая навигация").get_by_role("button", name="Избранное").click()
            page.get_by_role("button", name="Настроить: Тестовый автомобиль").click()
            page.get_by_role("spinbutton", name="Целевая цена").fill("100")
            page.get_by_role("button", name="Сохранить", exact=True).click()
            expect(page.get_by_text("$100", exact=True)).to_be_visible()
        else:
            expect(page.get_by_text("Демо-режим.", exact=True)).to_be_visible()
            screenshot(page, "demo-dashboard.png")
            page.get_by_role("button", name="Расширенный", exact=True).click()
            nav = page.get_by_role("navigation", name="Разделы")
            expect(nav).to_be_visible()
            screenshot(page, "demo-advanced.png")
            nav.get_by_role("button", name="Аналитика").click()
            expect(page.get_by_role("heading", name="История цен")).to_be_visible()
            expect(page.locator(".chart svg")).to_be_visible()
            screenshot(page, "demo-analytics.png")
            nav.get_by_role("button", name="Виртуальный перекуп").click()
            expect(page.get_by_role("heading", name="Виртуальный перекуп", exact=True)).to_be_visible()
            page.get_by_role("button", name="Портфель", exact=True).click()
            page.get_by_role("textbox", name="Название").fill("Проверка браузера")
            page.get_by_role("dialog").get_by_role("spinbutton", name="Комиссия симуляции, б.п.").fill("500")
            page.get_by_role("dialog").get_by_role("button", name="Создать портфель", exact=True).click()
            expect(page.get_by_role("heading", name="Виртуальный склад")).to_be_visible()
            page.get_by_role("button", name="Виртуальная покупка").click()
            items = page.get_by_role("dialog").get_by_role("combobox",name="Товар",exact=True)
            if items.input_value() == "":
                items.select_option(index=1)
            page.get_by_role("spinbutton", name="Цена за единицу").fill("100")
            page.get_by_role("button", name="Купить виртуально").click()
            expect(page.get_by_role("button", name="Продать",exact=True)).to_be_visible()
            page.get_by_role("button", name="Продать",exact=True).click()
            page.get_by_role("spinbutton", name="Цена за единицу").fill("200")
            page.get_by_role("button", name="Продать виртуально").click()
            expect(page.get_by_text("Виртуальная продажа записана")).to_be_visible()
            nav.get_by_role("button", name="Стратегии").click()
            page.get_by_role("button", name="Стратегия", exact=True).click()
            page.get_by_role("textbox", name="Название").fill("Браузерная проверка")
            page.get_by_role("spinbutton", name="Мин. скидка, %").fill("15")
            page.get_by_role("button", name="Сохранить стратегию").click()
            expect(page.get_by_text("Браузерная проверка", exact=True)).to_be_visible()
            nav.get_by_role("button", name="Настройки").click()
            expect(page.get_by_role("heading", name="Диагностика")).to_be_visible()
            page.get_by_role("button", name="Лагуна").click()
            expect(page.locator(".app-shell")).to_have_attribute("data-theme", "lagoon")
            page.set_viewport_size({"width": 430, "height": 860})
            page.get_by_role("button", name="Простой", exact=True).first.click()
            page.get_by_role("navigation", name="Быстрая навигация").get_by_role("button", name="Главная").click()
            expect(page.get_by_role("heading", name="Рынок в фокусе.")).to_be_visible()
            assert page.locator("body").evaluate("(b) => b.scrollWidth <= window.innerWidth"), "Mobile page scrolls horizontally"
            screenshot(page, "demo-compact.png")
        assert not errors, errors
        print("PASS scenario:", "demo" if demo else "production", flush=True)
    finally:
        page.close()
        core.stop()


def main():
    with TemporaryDirectory(prefix="vexora-browser-") as directory, sync_playwright() as p:
        binary = os.environ.get("VEXORA_CHROMIUM_EXECUTABLE")
        args = {"executable_path": binary, "args": ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"]} if binary else {}
        browser = p.chromium.launch(**args)
        try:
            scenario(browser, directory, False)
            scenario(browser, directory, True)
        finally:
            browser.close()
    print("PASS: production import/favorite/watch settings; demo charts, virtual purchase/sale, strategy, theme, compact")


if __name__ == "__main__":
    main()
