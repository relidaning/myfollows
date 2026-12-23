"""Offline simulation of extension keyboard conflicts; uses synthetic data."""
import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src/web'))
import ui


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.add_init_script("""(() => {
            window.extensionCalls = [];
            window.extensionOnWindow = false;
            // An earlier window-capture extension cannot be overridden by a page.
            window.addEventListener('keydown', event => {
                if (extensionOnWindow && event.code === 'Space') {
                    extensionCalls.push('early-window');
                    event.preventDefault(); event.stopImmediatePropagation();
                }
            }, true);
            // These handlers exist before the app's own script.
            for (const type of ['keydown', 'keypress', 'keyup']) {
                document.addEventListener(type, event => {
                    if (event.code !== 'Space') return;
                    extensionCalls.push(type);
                    event.preventDefault(); event.stopImmediatePropagation();
                }, true);
            }
        })()""")

        def serve(route):
            if route.request.url == "http://myfollows.test/":
                route.fulfill(content_type="text/html", body=ui.document()[0])
            else:
                route.fulfill(content_type="application/json", body=json.dumps({
                    "videos": [], "creators": [], "logged_in": True, "label_categories": ["frontend"],
                }))

        page.route("**/*", serve)
        page.goto("http://myfollows.test/")
        page.get_by_role("button", name="Search", exact=True).click()
        page.evaluate("""() => {
            document.activeElement.blur();
            window.commands=[];
            ytCommand = command => commands.push(command);
            openPlayer({id:'example',platform:'youtube',title:'Example',labels:[]});
            ytPlaying=false;
            // A later window listener is also blocked by the app.
            window.addEventListener('keydown', event => {
                if (event.code === 'Space') extensionCalls.push('late-window');
            }, true);
        }""")
        page.keyboard.press("Space")
        assert page.evaluate("commands.filter(c => c === 'playVideo' || c === 'pauseVideo')") == ["playVideo"]
        assert page.evaluate("extensionCalls") == []
        page.keyboard.down("Space")
        page.keyboard.down("Space")
        page.keyboard.up("Space")
        assert page.evaluate("commands.filter(c => c === 'playVideo' || c === 'pauseVideo')") == ["playVideo", "pauseVideo"]
        assert page.evaluate("extensionCalls") == []

        # The rating dialog assigns Space to its focused star.
        page.evaluate("openSheet()")
        page.wait_for_function("document.activeElement?.dataset.score === '1'")
        page.keyboard.press("Space")
        assert page.locator('#playerStars [data-score="1"]').get_attribute("aria-pressed") == "true"
        assert page.evaluate("commands.filter(c => c === 'playVideo' || c === 'pauseVideo')") == ["playVideo", "pauseVideo"]
        page.keyboard.press("Escape")

        # The app lets editable fields receive spaces normally.
        page.locator("#searchBox").focus()
        before = page.evaluate("extensionCalls.length")
        page.keyboard.press("Space")
        assert page.evaluate("extensionCalls.length") > before

        # A star still works by pointer when an extension captures Space first.
        page.evaluate("() => {extensionOnWindow=true;ytPlaying=false;commands=[];}")
        page.keyboard.press("Space")
        assert page.evaluate("commands.filter(c => c === 'playVideo' || c === 'pauseVideo')") == []
        page.evaluate("openSheet()")
        page.locator('#playerStars [data-score="4"]').click()
        assert page.evaluate("currentVideo.interest_score") == 4
        print("Keyboard conflicts: early document and late window handlers, repeats, rating and click fallback passed")
        browser.close()


if __name__ == "__main__":
    main()
