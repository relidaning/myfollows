"""Offline rating and automatic tag UI checks; run with python3 tests/tagging_browser.py."""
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
        page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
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
                route.fulfill(content_type="text/html", body=ui.document()[0])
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
                                    "source": "description", "tags": [
                                        "machine learning", "model evaluation", "training datasets",
                                        "image classification", "feature extraction", "neural networks",
                                    ]})
                return
            if request.url.endswith('/third/summary'):
                route.fulfill(json={"status": "ready", "summary": "A summary without tags",
                                    "source": "video frames", "tags": []})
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
        tags = page.locator("#playerSummaryTags")
        popup = page.get_by_role("region", name="AI info", include_hidden=True)
        toggle = page.get_by_role("button", name="AI info", exact=True)
        toggle.wait_for()
        assert toggle.inner_text().strip() == ""
        assert toggle.locator("svg").is_visible()
        assert popup.is_hidden()
        video = page.locator("#playerFrame").bounding_box()
        button = toggle.bounding_box()
        assert 0 <= button["x"] - video["x"] <= 12
        assert video["y"] + video["height"] / 2 < button["y"] + button["height"] < video["y"] + video["height"]
        caption = page.locator("#playerInfoOverlay")
        assert caption.evaluate("(el) => getComputedStyle(el).backgroundColor") == "rgba(0, 0, 0, 0)"
        assert caption.get_by_text("AI summary").count() == 0
        caption_bounds = caption.bounding_box()
        toggle.tap()
        assert toggle.get_attribute("aria-expanded") == "true"
        assert popup.get_by_text("A sample summary").is_visible()
        assert popup.get_by_text("Based on description").is_visible()
        tags.get_by_role("button", name="machine learning").wait_for()
        panel = popup.bounding_box()
        assert panel["y"] + panel["height"] < button["y"]
        assert abs(panel["x"] - button["x"]) < 1
        assert page.locator("#playerFrame").bounding_box() == video
        assert caption.bounding_box() == caption_bounds
        page.keyboard.press("Escape")
        assert popup.is_hidden()
        assert toggle.get_attribute("aria-expanded") == "false"
        page.keyboard.press("ArrowDown")
        page.locator("#playerRatingTags").get_by_text("machine learning").wait_for()
        page.wait_for_function("document.activeElement?.dataset.score === '1'")
        badge = page.locator("#playerRatingTags").get_by_role("button", name="machine learning")
        badge.tap()
        page.wait_for_selector('#playerRatingTags button[aria-pressed="false"]')
        assert writes[-1][1] == {"tag": "machine learning", "enabled": False}
        assert tags.get_by_role("button", name="machine learning").count() == 0
        badge.press("Enter")
        page.wait_for_function("""!document.querySelector('#playerRatingTags button[aria-pressed="false"]')""")
        assert writes[-1][1] == {"tag": "machine learning", "enabled": True}
        assert page.evaluate("currentVideo.id") == "first"
        page.keyboard.press("3")
        assert page.locator("#playerScoreDescription").inner_text() == "Fine"
        for score, label in enumerate(["Bad", "Not interested", "Fine", "Great", "Excellent"], 1):
            star = page.locator(f'#playerStars [data-score="{score}"]')
            assert star.get_attribute("aria-label").endswith(f": {label}")
        personal = page.get_by_label("My tags", exact=True)
        personal.fill(" deep learning，2026, deep learning ")
        personal.press("Enter")
        page.wait_for_function("currentVideo.id === 'second'")
        assert personal.input_value() == ""
        assert any(url.endswith("/first/score") and data.get("labels") == ["deep learning", "2026"]
                   for url, data in writes)
        toggle.tap()
        assert popup.get_by_text("Queued for summarization.").is_visible()
        assert popup.get_by_text("Based on description").count() == 0
        assert tags.is_hidden()
        toggle.tap()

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
        toggle.tap()
        assert popup.get_by_text("A summary without tags").is_visible()
        assert popup.get_by_text("Based on video frames").is_visible()
        assert tags.is_hidden()
        page.keyboard.press("Escape")
        assert any(url.endswith("/second/score") and data == {"score": 5} for url, data in writes)
        assert all(not url.endswith("/labels") for url, _ in writes)
        page.locator("#playerSheetToggle").click()
        action = page.get_by_role("button", name="Unsubscribe channel")
        action.click()
        dialog = page.get_by_role("dialog", name="Unsubscribe from Sample?")
        assert dialog.is_visible()
        assert "Only this video" in dialog.inner_text()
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

        page.set_viewport_size({"width": 667, "height": 320})
        page.evaluate("openPlayer({id:'first',platform:'youtube',user:'Sample',title:'First video'})")
        toggle.wait_for()
        button = toggle.bounding_box()
        video = page.locator("#playerFrame").bounding_box()
        assert 0 <= button["x"] - video["x"] <= 12
        rail = page.locator("#playerRail").bounding_box()
        assert button["y"] >= rail["y"] + rail["height"] or button["x"] + button["width"] <= rail["x"]
        toggle.tap()
        tags.get_by_role("button", name="neural networks").tap()
        assert page.locator("#playerOverlay").is_hidden()
        assert page.locator("#labelFilter").evaluate("(el) => el.selectedOptions[0].dataset.aiLabel") == "neural networks"

        print("Ratings, AI summary pop-up, automatic tags, and background unsubscribe passed")
        browser.close()


if __name__ == "__main__":
    main()
