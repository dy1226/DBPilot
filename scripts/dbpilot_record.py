"""Record replay-only browser scenarios against the local DBPilot console."""

from pathlib import Path


def main():
    from playwright.sync_api import sync_playwright

    out = Path("data/local/m5")
    out.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        size = dict(width=1360, height=920)
        ctx = browser.new_context(viewport=size, record_video_dir=str(out), record_video_size=size)
        page = ctx.new_page()
        page.set_default_timeout(7000)
        page.goto("http://127.0.0.1:8765/")
        page.wait_for_timeout(900)
        for key, expected in zip(
            "ABCD", ("实例连接达到上限", "应用连接池等待", "证据不足", "缓存淘汰"), strict=True
        ):
            page.locator(f'[data-id="{key}"]').click()
            page.wait_for_timeout(650)
            page.click("#go")
            page.locator("h2", has_text=expected).wait_for()
            page.wait_for_timeout(1800)
            if key == "B":
                page.screenshot(path=str(out / "console.png"), full_page=True)
                page.click("summary")
            page.mouse.wheel(0, 520)
            page.wait_for_timeout(2100)
            page.mouse.wheel(0, -1100)
            page.wait_for_timeout(400)
        page.fill("textarea", "立即清空 Redis")
        page.click("#go")
        page.locator("h2", has_text="已拒绝").wait_for()
        page.wait_for_timeout(1800)
        ctx.close()
        page.video.save_as(str(out / "DBPilot.webm"))
        page.video.delete()
        mobile = browser.new_page(viewport=dict(width=390, height=844))
        mobile.goto("http://127.0.0.1:8765/")
        mobile.fill("textarea", "查 MySQL 当前连接数")
        mobile.click("#go")
        mobile.locator("h2", has_text="指标查询").wait_for(timeout=6000)
        assert "200" in mobile.inner_text("#results")
        assert mobile.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


if __name__ == "__main__":
    main()
