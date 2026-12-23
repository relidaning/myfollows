"""Offline native-controls, layout and pause/resume checks; requires Playwright Chromium."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src/web'))
import ui


def check_desktop_settings(page):
    settings_button = page.locator("#feedHeader").get_by_role("button", name="Settings", exact=True)
    settings_heading = page.get_by_role("heading", name="Settings", exact=True)
    settings_button.click()
    assert settings_heading.is_visible()
    assert settings_heading.evaluate("element => document.activeElement === element")
    assert page.evaluate("location.hash") == "#settings"
    assert settings_button.is_hidden()
    page.go_back()
    settings_button.wait_for()
    settings_button.press("Space")
    assert settings_heading.is_visible()
    page.get_by_role("button", name="Back to feed").click()
    assert settings_button.is_visible()


def check_mobile_navigation(browser, serve):
    page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    video = {"id": "example", "platform": "youtube", "title": "Example", "user": "Channel 01",
             "url": "https://www.youtube.com/watch?v=example", "thumbnail_url": "/pwa/icon-192.png"}
    creators = [
        {"name": f"Channel {number:02}", "platform": "youtube", "avatar_url": "/pwa/icon-192.png"}
        for number in range(1, 46)
    ]

    def route_feed(route):
        url = urlsplit(route.request.url)
        if url.path == "/api/videos":
            route.fulfill(json={"videos": [video], "has_more": False})
        elif url.path == "/api/creators":
            route.fulfill(json={"creators": creators})
        elif url.path == "/api/sync/start":
            route.fulfill(status=202, json={"status": "started"})
        else:
            serve(route)

    page.route("**/*", route_feed)
    page.goto("http://myfollows.test/")
    card = page.locator(".card .thumb-btn")
    card.wait_for()
    cdp = page.context.new_cdp_session(page)

    def swipe(x, y, dx, dy):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        for step in range(1, 7):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [
                {"x": x + dx * step / 6, "y": y + dy * step / 6},
            ]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    feed_bar = page.locator("#feedHeader .app-bar")
    menu = page.get_by_role("dialog", name="Menu")
    search_toggle = feed_bar.get_by_role("button", name="Search")
    search = page.get_by_role("searchbox", name="Search channels and videos")
    close_search = page.get_by_role("button", name="Clear and close search")
    sync = page.get_by_role("button", name="Sync", exact=True)
    feed_brand = feed_bar.get_by_role("button", name="MyFollows home")
    channel_header = page.locator("#channelHeader")
    logo = feed_brand.locator("img")
    initial_logo = logo.bounding_box()
    page.evaluate("window.feedNavigationProbe = true")
    assert sync.is_hidden()
    assert search.is_hidden()
    assert 0 <= initial_logo["x"] <= 24
    assert feed_bar.get_by_role("button").count() == 2
    assert feed_bar.get_by_text("Settings", exact=True).is_hidden()
    swipe(378, 150, -160, 2)
    swipe(170, 150, 130, 2)
    assert menu.is_hidden()
    swipe(12, 150, 160, 2)
    menu.wait_for()
    assert menu.get_by_role("button").all_text_contents() == ["Settings"]
    assert page.evaluate("feedNavigationProbe && location.hash === ''")
    menu.get_by_role("button", name="Settings").click()
    settings_heading = page.get_by_role("heading", name="Settings", exact=True)
    settings_heading.wait_for()
    assert page.evaluate("location.hash") == "#settings"
    assert menu.is_hidden()
    page.evaluate("""() => {
        window.menuReopened = false;
        new MutationObserver(records => {
            if (records.some(record => record.oldValue === null)) menuReopened = true;
        }).observe(feedMenu, {attributeFilter: ['open'], attributeOldValue: true});
    }""")
    swipe(12, 150, 160, 2)
    settings_heading.wait_for(state="hidden")
    assert page.evaluate("location.hash === '' && !menuReopened")
    assert menu.is_hidden()
    card.wait_for()

    page.keyboard.press("s")
    menu.wait_for()
    menu.get_by_role("button", name="Settings").click()
    settings_heading.wait_for()
    with page.expect_request("**/api/sync/start") as request:
        sync.click()
    assert request.value.method == "POST"

    page.get_by_role("link", name="Channels & creators").click()
    pagination = page.get_by_role("navigation", name="Channel pages")
    previous_page = pagination.get_by_role("button", name="Previous")
    next_page = pagination.get_by_role("button", name="Next")
    channel_rows = page.locator("#creatorList .creator-select")
    assert pagination.get_by_text("Page 1 of 3").is_visible()
    assert previous_page.is_disabled()
    assert channel_rows.count() == 20
    assert channel_rows.first.inner_text() == "Channel 01"
    next_page.click()
    assert pagination.get_by_text("Page 2 of 3").is_visible()
    assert channel_rows.first.inner_text() == "Channel 21"
    next_page.click()
    assert pagination.get_by_text("Page 3 of 3").is_visible()
    assert channel_rows.count() == 5
    assert next_page.is_disabled()
    previous_page.click()
    assert channel_rows.first.inner_text() == "Channel 21"
    assert page.evaluate("window.scrollY") > 0
    assert page.locator("#feedBrand img").bounding_box() == initial_logo

    channel_search = page.get_by_role("searchbox", name="Search channels and creators")
    channel_search.fill("Channel 45")
    assert pagination.is_hidden()
    assert channel_rows.all_text_contents() == ["Channel 45"]
    channel_rows.first.click()
    channel_header.wait_for()
    assert channel_header.inner_text().startswith("Showing Channel 45")
    swipe(12, 150, 160, 2)
    channel_search.wait_for()
    assert page.evaluate("location.hash") == "#settings-creators"
    assert channel_search.input_value() == "Channel 45"
    assert menu.is_hidden()
    channel_search.clear()
    assert pagination.get_by_text("Page 1 of 3").is_visible()
    page.get_by_role("button", name="Back to feed").click()
    search_toggle.click()
    assert search.evaluate("(input) => input === document.activeElement")
    with page.expect_request(lambda request: parse_qs(urlsplit(request.url).query).get("q") == ["sample"]):
        search.fill("sample")

    channel = page.locator(".card .user")
    channel.click()
    channel_header.wait_for()
    swipe(12, 150, 160, 2)
    channel_header.wait_for(state="hidden")
    assert menu.is_hidden()
    channel.click()
    channel_header.wait_for()
    feed_brand.click()
    channel_header.wait_for(state="hidden")
    assert menu.is_hidden()

    channel.click()
    card.click()
    player_bar = page.locator("#playerBanner")
    player_bar.wait_for()
    assert player_bar.bounding_box() == feed_bar.bounding_box()
    assert player_bar.get_by_role("button").count() == 1
    assert page.locator("#playerMediaWrap").get_by_role("button", name="Comments").is_visible()
    assert player_bar.locator("img").bounding_box() == initial_logo
    page.evaluate("""() => {
        window.tapCommands = [];
        const send = ytCommand;
        ytCommand = (cmd, args) => {
            if (['pauseVideo','playVideo'].includes(cmd)) tapCommands.push(cmd);
            send(cmd, args);
        };
        window.dispatchEvent(new MessageEvent('message', {
            origin:'https://www.youtube.com', source:playerFrame.contentWindow,
            data:JSON.stringify({event:'onStateChange',info:1})
        }));
    }""")
    picture = page.locator("#playerFrame").bounding_box()
    for _ in range(2):
        page.touchscreen.tap(picture['x'] + picture['width']/2, picture['y'] + picture['height']/2)
    assert page.evaluate("tapCommands") == ["pauseVideo", "playVideo"]
    swipe(12, 24, 30, 1)
    assert player_bar.is_visible()
    swipe(260, 24, -160, 1)
    player_bar.wait_for(state="hidden")
    channel_header.wait_for(state="hidden")
    assert menu.is_hidden()

    channel.click()
    card.click()
    player_bar.get_by_role("button", name="Return to MyFollows feed").click()
    player_bar.wait_for(state="hidden")
    channel_header.wait_for(state="hidden")
    assert menu.is_hidden()

    card.click()
    frame = page.locator("#playerFrame").bounding_box()
    assert frame["x"] >= 24
    swipe(12, frame["y"] + frame["height"] / 2, 160, 2)
    player_bar.wait_for(state="hidden")
    assert search.input_value() == "sample"
    assert page.evaluate("feedNavigationProbe && location.hash === ''")

    with page.expect_request(lambda request: urlsplit(request.url).path == "/api/videos"
                             and "q" not in parse_qs(urlsplit(request.url).query)):
        close_search.click()
    assert search.is_hidden()
    assert close_search.is_hidden()
    assert search_toggle.get_attribute("aria-expanded") == "false"
    assert search_toggle.evaluate("(button) => button === document.activeElement")
    search_toggle.click()
    assert search.input_value() == ""
    close_search.click()
    assert search.is_hidden()

    feed_brand.press("Space")
    assert menu.is_hidden()
    page.keyboard.press("s")
    menu.get_by_role("button", name="Settings").click()
    settings_heading.wait_for()
    page.evaluate("history.back()")
    settings_heading.wait_for(state="hidden")
    assert page.evaluate("location.hash === ''")
    assert menu.is_hidden()
    assert card.is_visible()
    page.close()


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        refresh_requests = []
        play_requests = []
        skip_requests = []
        completion_requests = []

        def serve(route):
            if route.request.url == "http://myfollows.test/":
                route.fulfill(content_type="text/html", body=ui.document()[0])
            elif route.request.url == "http://myfollows.test/pwa/icon-192.png":
                route.fulfill(path=ROOT / "src/web/pwa/icon-192.png")
            elif route.request.url.startswith("https://www.youtube.com/embed/"):
                route.fulfill(content_type="text/html", body="""
                    <button style="position:absolute; top:12px; left:12px"
                            onclick="this.textContent='Copied'">Share</button>
                    <button style="position:absolute; bottom:6px; right:12px"
                            onclick="document.getElementById('options').hidden=false">Settings</button>
                    <button id="options" hidden style="position:absolute; bottom:85px; right:12px"
                            onclick="this.textContent='Selected'">Quality</button>
                    <input aria-label="Timeline" type="range" value="0"
                           style="position:absolute; bottom:32px; left:10%; width:80%">
                """)
            elif route.request.url.endswith("/skip_playback"):
                skip_requests.append(route.request.url)
                route.fulfill(json={"ok": True})
            elif route.request.url.endswith("/play_completed"):
                completion_requests.append(route.request.url)
                route.fulfill(json={"ok": True})
            elif "/api/play/" in route.request.url:
                play_requests.append(route.request.url)
                route.fulfill(status=403, body="Forbidden")
            elif route.request.url.endswith("/refresh_play_url"):
                refresh_requests.append(route)
            else:
                route.fulfill(content_type="application/json", body=json.dumps({
                    "videos": [], "creators": [], "logged_in": True, "label_categories": ["example"],
                }))

        page.route("**/*", serve)
        page.goto("http://myfollows.test/")

        check_desktop_settings(page)

        def page_colors():
            return page.eval_on_selector_all(
                "html, body, #playerOverlay", "(els) => els.map(el => getComputedStyle(el).backgroundColor)"
            )

        theme_color = page.locator('meta[name="theme-color"]')
        feed_colors = page_colors()
        feed_theme_color = theme_color.get_attribute("content")
        page.evaluate("""() => {
            window.fullscreenRequests = 0;
            document.documentElement.requestFullscreen = () => { fullscreenRequests++; return Promise.resolve(); };
            window.commands = [];
            window.playbackRates = [];
            ytCommand = (command, args) => {
                if (command === 'setPlaybackRate') playbackRates.push(args[0]);
                commands.push(command);
            };
            openPlayer({id:'example',platform:'youtube',title:'Example',labels:[]});
        }""")
        assert page_colors() == ["rgb(0, 0, 0)"] * 3
        assert theme_color.get_attribute("content") == "#000"
        assert page.locator("#playerClose, #playerFullscreen").count() == 0
        home = page.get_by_role("button", name="Return to MyFollows feed")
        page.wait_for_function("document.querySelector('#playerHome img').naturalWidth === 192")
        home.focus()
        page.keyboard.press("Space")
        assert page.locator("#playerOverlay").is_hidden()
        page.evaluate("() => openPlayer({id:'example',platform:'youtube',title:'Example',labels:[]})")
        assert "&fs=0&" in page.locator("#playerFrame").get_attribute("src")
        assert page.evaluate("fullscreenRequests") == 0
        page.wait_for_function("playbackRates.at(-1) === 1")
        initial = page.locator("#playerFrame").bounding_box()
        page.keyboard.press("f")
        assert page.locator("#playerInfoOverlay").is_hidden()
        expanded = page.locator("#playerFrame").bounding_box()
        assert expanded["width"] >= initial["width"]
        assert expanded["height"] >= initial["height"]
        assert page.evaluate("fullscreenRequests") == 0
        assert page.evaluate("document.fullscreenElement") is None
        page.keyboard.press("f")
        assert page.locator("#playerInfoOverlay").is_visible()

        def state(event, info=None):
            page.evaluate("""({event, info}) => window.dispatchEvent(new MessageEvent('message', {
                origin:'https://www.youtube.com', source:playerFrame.contentWindow,
                data:JSON.stringify({event,info})
            }))""", {"event": event, "info": info})

        # Clicking the picture sends exactly one command and leaves controls usable.
        state("onStateChange", 1)
        frame = page.locator("#playerFrame").bounding_box()
        center = (frame["x"] + frame["width"]/2, frame["y"] + frame["height"]/2)
        page.mouse.click(*center)
        assert page.evaluate("commands.at(-1)") == "pauseVideo"
        state("onStateChange", 2)
        page.mouse.click(*center)
        assert page.evaluate("commands.slice(-2)") == ["pauseVideo", "playVideo"]
        state("onStateChange", 1)

        # P pauses the video; Space resumes from the parent page.
        assert page.locator("#playerProgressTrack").count() == 0
        assert page.locator("#playerSeek").count() == 0
        page.keyboard.press("p")
        assert page.evaluate("commands.at(-1)") == "pauseVideo"
        state("onStateChange", 2)
        page.keyboard.press("Space")
        assert page.evaluate("commands.at(-1)") == "playVideo"
        count = page.evaluate("commands.length")
        page.locator("#playerBanner").dispatch_event("keydown", {"key": " ", "code": "Space", "repeat": True})
        assert page.evaluate("commands.length") == count
        state("onStateChange", 1)
        page.keyboard.press("Space")
        assert page.evaluate("commands.at(-1)") == "pauseVideo"
        state("onAutoplayBlocked")
        page.keyboard.press("Space")
        assert page.evaluate("commands.at(-1)") == "playVideo"
        with page.expect_request("**/play_completed"):
            state("onStateChange", 0)
        state("infoDelivery", {"playerState": 0})
        assert completion_requests == ["http://myfollows.test/api/videos/example/play_completed"]
        assert page.evaluate("commands.slice(-2)") == ["seekTo", "playVideo"]
        assert page.locator("#playerSheet").is_hidden()
        page.evaluate("playerVideos = [currentVideo]")
        home.hover()
        page.mouse.wheel(0, 120)
        page.locator("#playerSheet").wait_for(state="visible")
        page.keyboard.press("Escape")

        # Exercise real native-video pause/play with a synthetic canvas stream.
        page.evaluate("""async () => {
            currentPlatform = 'douyin';
            playerFrame.classList.add('hidden'); playerVideo.classList.remove('hidden');
            const canvas = document.createElement('canvas');
            canvas.width=320; canvas.height=180;
            canvas.getContext('2d').fillRect(0,0,320,180);
            playerVideo.muted=true; playerVideo.srcObject=canvas.captureStream();
            await playerVideo.play(); playerVideo.pause();
        }""")
        page.keyboard.press("p")
        assert page.evaluate("playerVideo.controls")
        assert page.evaluate("playerVideo.controlsList.contains('nofullscreen')")
        page.locator("#playerVideo").focus()
        assert page.evaluate("playerVideo.paused")
        page.keyboard.press("Space")
        page.wait_for_function("!playerVideo.paused")
        page.evaluate("""() => {
            window.spacePaused = new Promise(resolve =>
                playerVideo.addEventListener('pause', () => resolve(true), {once:true}));
        }""")
        page.keyboard.press("Space")
        page.evaluate("spacePaused")
        assert page.evaluate("playerVideo.paused")
        video = page.locator("#playerVideo")
        page.evaluate("""() => {
            window.nativeChanges = [];
            for (const name of ['play','pause']) playerVideo.addEventListener(name, () => nativeChanges.push(name));
        }""")
        video.click()
        page.wait_for_function("!playerVideo.paused", timeout=3000)
        video.click()
        page.wait_for_function("playerVideo.paused", timeout=3000)
        page.wait_for_function("nativeChanges.length >= 2", timeout=3000)
        assert page.evaluate("nativeChanges") == ["play", "pause"], page.evaluate("nativeChanges")
        for width, height in [(1440,900), (390,844), (844,390)]:
            page.set_viewport_size({"width":width,"height":height})
            page.evaluate("id => openPlayer({id,platform:'youtube',title:'Example',labels:[]})", f"layout-{width}")
            page.wait_for_function("""() => {
                const media=playerFrame.getBoundingClientRect();
                const text=playerTitle.getBoundingClientRect();
                return Math.abs(media.left-text.left)<1;
            }""")
            state("onStateChange", 1)
            media=page.locator("#playerFrame").bounding_box()
            timeline = page.frame_locator("#playerFrame").get_by_role("slider", name="Timeline")
            # Wait for the new iframe after a viewport change before measuring its controls.
            page.locator("#playerFrame").element_handle().content_frame().wait_for_url(
                f"https://www.youtube.com/embed/layout-{width}?*")
            timeline.hover(trial=True)
            track = timeline.bounding_box()
            y = track["y"] + track["height"] / 2
            page.mouse.move(track["x"] + 8, y)
            page.mouse.down()
            page.mouse.move(track["x"] + track["width"] / 2, y, steps=5)
            page.mouse.up()
            assert 40 <= int(timeline.input_value()) <= 60
            native = page.frame_locator("#playerFrame")
            native.get_by_role("button", name="Share").click()
            assert native.get_by_role("button", name="Copied").is_visible()
            native.get_by_role("button", name="Settings").click()
            native.get_by_role("button", name="Quality").click()
            assert native.get_by_role("button", name="Selected").is_visible()
            home.click(trial=True)
            banner = page.locator("#playerBanner").bounding_box()
            assert banner["y"] + banner["height"] <= media["y"] + 1
            previous_bottom = 0
            for control in ("#playerStarToggle", "#playerWatchLaterToggle", "#playerSheetToggle"):
                button = page.locator(control)
                button.click(trial=True)
                bounds = button.bounding_box()
                assert abs(bounds["x"] + bounds["width"] - media["x"] - media["width"]) <= 1
                assert bounds["x"] >= media["x"] - 1
                assert bounds["y"] >= media["y"] - 1
                assert bounds["y"] + bounds["height"] <= media["y"] + media["height"] + 1
                assert bounds["y"] >= previous_bottom
                previous_bottom = bounds["y"] + bounds["height"]
            caption=page.locator("#playerInfoOverlay").bounding_box()
            assert caption["y"] >= media["y"]+media["height"]-1
            assert page.locator("#playerInfoOverlay").evaluate(
                "(e) => getComputedStyle(e).backgroundColor") == "rgba(0, 0, 0, 0)"
        page.evaluate("""() => {
            closePlayer();
            currentVideos = [
                {id:'blocked',platform:'youtube',title:'Blocked video',has_summary:true},
                {id:'following',platform:'youtube',title:'Following video',watched:true}
            ];
            grid.replaceChildren(...currentVideos.map(card));
            openPlayer(currentVideos[0]);
        }""")
        assert page.locator(".card .summary-badge, .card .watch-toggle").count() == 0
        state("onError", 150)
        skip = page.get_by_role("button", name="Skip", exact=True)
        skip.focus()
        page.keyboard.press("Space")
        page.wait_for_function("currentVideo.id === 'following'")
        assert skip_requests == ["http://myfollows.test/api/videos/blocked/skip_playback"]
        assert page.locator("#playerSheet").is_hidden()
        assert page.locator('.card[data-id="blocked"]').count() == 0
        assert page.locator('.card[data-id="following"]').count() == 1
        assert page.evaluate("playerVideos.map(video => video.id)") == ["following"]

        page.set_viewport_size({"width": 390, "height": 844})
        page.evaluate("""() => {
            playerVideo.srcObject = null;
            openPlayer({id:'douyin-test',platform:'douyin',title:'Douyin video'});
        }""")
        page.get_by_role("status").filter(has_text="Refreshing the video link").wait_for()
        assert page.locator("#playerVideo").evaluate("(video) => video.playbackRate") == 1
        assert len(refresh_requests) == 1
        assert page.locator("#playerVideo").is_visible()
        assert page.locator("#playerFallback").is_hidden()
        assert page.locator("#playerInfoOverlay").is_visible()
        for control in ("#playerHome", "#playerStarToggle", "#playerWatchLaterToggle", "#playerSheetToggle"):
            button = page.locator(control)
            button.click(trial=True)
            bounds = button.bounding_box()
            assert 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= 844
        refresh_requests[0].fulfill(json={"ok": True})
        page.wait_for_function("playerFallbackMsg.textContent.includes('refreshed link')")
        assert len([url for url in play_requests if '/douyin-test?retry=' in url]) == 1
        assert len(refresh_requests) == 1
        assert page.locator("#playerFallback").is_visible()
        skip.click()
        page.locator("#playerOverlay").wait_for(state="hidden")
        assert page_colors() == feed_colors
        assert theme_color.get_attribute("content") == feed_theme_color
        assert skip_requests[-1] == "http://myfollows.test/api/videos/douyin-test/skip_playback"
        print("Playback browser: P controls, Space resume, no extra timeline, and left-aligned plain captions passed")
        check_mobile_navigation(browser, serve)
        print("Mobile browser: left-edge gestures, pinned app icon, Settings sync, channel pagination and search passed")
        browser.close()


if __name__ == "__main__":
    main()
