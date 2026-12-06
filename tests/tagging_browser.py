"""Offline rating and automatic tag UI checks; run with python3 tests/tagging_browser.py."""
import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 390, "height": 844})
        writes = []
        fail_score = False
        removal_result = {"status": "pending"}
        videos = [
            {"id": name, "platform": "youtube", "user": "Sample", "title": name, "labels": []}
            for name in ["first", "second", "third"]
        ]

        def route_request(route):
            nonlocal fail_score
            request = route.request
            if request.url == "http://myfollows.test/":
                route.fulfill(content_type="text/html", body=(ROOT / "src/web/ui.html").read_text())
                return
            if request.method == "POST":
                writes.append((request.url, request.post_data_json))
                if request.url.endswith("/unfollow_creator"):
                    route.fulfill(status=202, json={"job_id": "test-job"})
                    return
                if fail_score and request.url.endswith("/score"):
                    route.fulfill(status=500, body="{}")
                    return
            if request.url.endswith("/api/creator_removals/test-job"):
                route.fulfill(json=removal_result)
                return
            if request.url.endswith('/first/summary'):
                route.fulfill(json={"status": "ready", "summary": "A sample summary",
                                    "source": "description", "tags": ["machine learning"]})
                return
            if request.url.endswith('/summary'):
                route.fulfill(json={"status": "pending", "tags": []})
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "videos": [], "creators": [], "logged_in": True,
            }))

        page.route("**/*", route_request)
        page.goto("http://myfollows.test/")
        page.evaluate("""videos => {
            currentVideos = videos;
            openPlayer(videos[0]);
        }""", videos)
        page.locator("#playerSummaryTags").get_by_role("button", name="machine learning").wait_for()
        assert not page.locator("#playerSummary").evaluate("(details) => details.open")
        page.keyboard.press("ArrowDown")
        page.locator("#playerRatingTags").get_by_text("machine learning").wait_for()
        assert page.locator("#playerRatingTags button, #labelAddBtn, #recommendedBtn").count() == 0
        page.wait_for_function("document.activeElement?.dataset.score === '1'")
        page.keyboard.press("3")
        assert page.locator("#playerScoreDescription").inner_text() == "Great"
        page.keyboard.press("Enter")
        page.wait_for_function("currentVideo.id === 'second'")

        # Ratings can advance even while automatic tags are pending.
        page.locator("#playerSheetToggle").click()
        page.locator("#playerSubmitBtn").click()
        assert page.locator("#playerRatingStatus").inner_text() == "Choose a score."
        assert page.locator("#playerRatingTags").inner_text() == ""
        fail_score = True
        page.keyboard.press("5")
        page.keyboard.press("Enter")
        page.wait_for_function("playerRatingStatus.textContent.includes('Could not save')")
        assert page.evaluate("currentVideo.id") == "second"
        fail_score = False
        page.wait_for_function("!navLocked && !playerSubmitBtn.disabled")
        page.keyboard.press("Enter")
        page.wait_for_function("currentVideo.id === 'third'")
        assert any(url.endswith("/second/score") and data == {"score": 5} for url, data in writes)
        assert all(not url.endswith("/labels") for url, _ in writes)
        page.locator("#playerSheetToggle").click()
        action = page.get_by_role("button", name="Unsubscribe channel")
        action.click()
        dialog = page.get_by_role("dialog", name="Unsubscribe from Sample?")
        assert dialog.is_visible()
        assert dialog.get_by_role("button", name="Cancel").evaluate("(el) => el === document.activeElement")
        page.keyboard.press("Escape")
        assert not dialog.is_visible()
        assert page.locator("#playerSheet").is_visible()
        action.click()
        page.keyboard.press("Space")
        assert not dialog.is_visible()
        assert not any(url.endswith("/unfollow_creator") for url, _ in writes)
        action.click()
        dialog.get_by_role("button", name="Unsubscribe", exact=True).click()
        page.wait_for_function("!currentVideo && creatorRemovalNotice.textContent.includes('Unsubscribing')")
        page.evaluate("openPlayer({id:'other',platform:'youtube',user:'Other channel',title:'Other video'})")
        removal_result.update(status="done", live_unfollowed=True)
        page.wait_for_function("creatorRemovalNotice.textContent === 'Unsubscribed from Sample.'")
        assert page.evaluate("currentVideo.id") == "other"
        assert sum(url.endswith("/unfollow_creator") for url, _ in writes) == 1

        print("Ratings, automatic tags, and background unsubscribe passed")
        browser.close()


if __name__ == "__main__":
    main()
