"""Проверка автономного макета. Для обычного просмотра достаточно index.html."""

from pathlib import Path
from shutil import which

from playwright.sync_api import expect, sync_playwright


def main():
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=which("chromium"))
        context = browser.new_context(offline=True, viewport={"width": 1200, "height": 960})
        page = context.new_page()
        page.set_default_timeout(4000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on("request", lambda req: errors.append(req.url) if req.url.startswith("http") else None)
        page.goto(Path(__file__).with_name("index.html").resolve().as_uri())

        def click(action):
            page.locator(f'[data-do="{action}"]').first.click()

        def fill(field, value):
            page.locator(f'[data-f="{field}"]').first.fill(value)

        change = page.locator('[data-decision="1"]')
        change.check()
        click("acceptfile")
        expect(page.locator(".builder .mark")).to_have_text(
            ["CC15 · новый", "RC03 · новый адрес", "PC02 · оставлен"]
        )

        page.reload()
        expect(change).not_to_be_checked()
        click("page:1")
        click("open:0")
        first = page.locator('[data-drag="reg:0"]')
        expect(first).to_contain_text("Температура")
        first.drag_to(page.locator('[data-drag="reg:1"]'))
        expect(first).to_contain_text("Влажность")

        for kind, name, prefix in [(0, "Шкаф вентиляции", "VC"), (1, "Насосная", "NS")]:
            click("page:1")
            click(f"newtpl:{kind}")
            fill("typename", name)
            fill("prefix", prefix)
            click("createtype")
            if kind == 0:
                click("put:0")
                click("put:1")
            else:
                click("series:4")
                click("savegroup")
                expect(page.locator(".seriesrow").last).to_contain_text("Шкаф вентиляции")

        click("page:2")
        fill("val0", "25")
        expect(page.locator("[data-test]")).to_contain_text("16,69 °C")
        click("page:3")
        click("word:3")
        expect(page.locator(".packetrail")).to_contain_text("00 05 → 5 → биты 0000000000000101")
        click("event:3")
        expect(page.locator(".packetrail")).to_contain_text("Не хватает двух байт")
        browser.close()

    if errors:
        raise RuntimeError("\n".join(errors))
    print("ОК · сверка, сброс, перестановка, шаблоны, формула, пакеты. Сеть не использовалась.")


if __name__ == "__main__":
    main()
