"""Optional real-browser smoke. pip install playwright; uses local Chrome."""
import argparse
import json
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://123.57.40.246")
    parser.add_argument("--chrome", default="C:/Program Files/Google/Chrome/Application/chrome.exe")
    parser.add_argument("--output", default="validation/browser")
    args = parser.parse_args()
    folder = Path(args.output)
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chrome, headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(args.url, wait_until="networkidle")
        expect(page.get_by_role("heading", name="🍲 人间食事")).to_be_visible(timeout=30000)
        expect(page.get_by_text("当前连接未启用持久历史", exact=False)).to_be_visible()
        page.get_by_role("button", name="离线基础演示", exact=True).click()
        expect(page.get_by_text("采购估算总计", exact=False).last).to_be_visible(timeout=45000)
        expect(page.get_by_test_id("stDataFrame").last.locator("canvas").first).to_be_visible(timeout=15000)
        expect(page.get_by_text("全家本次规划总热量", exact=False).last).to_be_visible()
        assert page.get_by_text("菜品ID：", exact=False).count() == 0
        assert page.get_by_text("证据完整性", exact=True).count() == 0
        assert page.get_by_test_id("stChatMessage").count() == 2
        page.screenshot(path=str(folder/"desktop.png"), full_page=True)
        page.get_by_role("button", name="食事小助手", exact=False).click()
        expect(page.get_by_label("问问小助手", exact=True)).to_be_visible()
        page.keyboard.press("Escape")
        # A separate browser must not see the first browser's menu or messages.
        isolated = browser.new_context(viewport={"width": 390, "height": 844})
        other = isolated.new_page()
        other.goto(args.url, wait_until="networkidle")
        expect(other.get_by_role("heading", name="🍲 人间食事")).to_be_visible(timeout=30000)
        assert other.get_by_test_id("stChatMessage").count() == 0
        other.screenshot(path=str(folder/"mobile.png"), full_page=True)
        assert not errors, errors
        result = {"desktop_render": True, "offline_plan": True, "assistant_panel": True,
                  "browser_isolation": True, "mobile_render": True, "compact_default": True, "javascript_errors": errors}
        (folder/"result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result))
        browser.close()


if __name__ == "__main__":
    main()
