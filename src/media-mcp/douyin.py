"""Douyin browser session, account login, and follow-feed collection."""

import asyncio
import logging
import time
from typing import Optional

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

import common
from common import _db

_log = logging.getLogger(__name__)

DOUYIN_HOME = "https://www.douyin.com/"
FOLLOW_FEED_URL = "https://www.douyin.com/follow"

# Best-effort selectors — see module docstring. Confirmed 2026-07-28: the QR
# is not a plain <img>/<canvas> — Douyin renders it as a Lottie-animated SVG
# (base64 webp frames) nested inside the stable id #default_scan_code_guide,
# itself inside #douyin_login_comp_scan_code. The broader fallbacks below are
# kept in case Douyin swaps the rendering approach again.
QR_SELECTOR = (
    "#default_scan_code_guide, #animate_qrcode_container, "
    "#douyin_login_comp_scan_code, img[alt*='二维码'], "
    "[class*='qrcode'] img, [class*='qrcode'] canvas"
)
LOGGED_IN_SELECTOR = "[class*='avatar'], [data-e2e='user-avatar']"
NEXT_ARROW_SELECTOR = "[data-e2e='video-switch-next-arrow']"
SAVE_LOGIN_DIALOG_DISMISS_TEXT = "取消"  # "Cancel" on the post-login "save login info?" prompt
MAX_NEXT_CLICKS = 40
NEXT_CLICK_WAIT_MS = 1800
# A click on the next arrow that can't land (a popup covering it) gives up
# after this long instead of Playwright's default 30 s.
NEXT_CLICK_TIMEOUT_MS = 10000

# ---------------------------------------------------------------------------
# Browser lifecycle — single shared instance for the life of the process.
# Playwright objects aren't safe for concurrent use, so all tools serialize
# through _lock.
# ---------------------------------------------------------------------------

_lock = asyncio.Lock()
_playwright = None
_browser = None
_context = None
_login_page: Optional[Page] = None
_login_qr: Optional[bytes] = None


async def _get_context(fresh: bool):
    """Return the shared browser context, (re)creating it if needed.

    fresh=True discards any existing context and starts an anonymous one
    (used to kick off a new login). fresh=False reuses the persisted
    storage_state (cookies) from a prior successful login.
    """
    global _playwright, _browser, _context, _login_page, _login_qr

    if _playwright is None:
        _playwright = await async_playwright().start()
    if _browser is not None and not _browser.is_connected():
        # The cached Chromium died (crash / OOM kill) while idle between
        # syncs. Its context and pages are dead with it and every call on
        # them raises TargetClosedError forever, so drop them and relaunch
        # instead of failing every sync until the container is restarted.
        _log.warning("Cached Douyin browser is gone — relaunching")
        _browser = None
        _context = None
        _login_page = None
        _login_qr = None
    if _browser is None:
        # --disable-blink-features=AutomationControlled trims the most
        # obvious automation fingerprint. This does NOT fix Douyin serving
        # a 验证码中间页 (CAPTCHA interstitial) on the very first request —
        # that's server-side IP/risk-control, decided before any JS runs,
        # and no client-side flag can work around it. See SKILL.md.
        _browser = await _playwright.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )

    if fresh and _context is not None:
        await _context.close()
        _context = None
        # Closing the context closed any login page in it. Keeping the
        # reference would make _login_poll_impl report "in_progress" for
        # good if the login start that follows fails (captcha wall), and the
        # UI never starts a new login while one is reported in progress.
        _login_page = None

    if _context is None:
        kwargs = {
            "locale": "zh-CN",
            "viewport": {"width": 1280, "height": 800},
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
            ),
        }
        if not fresh:
            state = common.get_browser_session("douyin")
            if state is not None:
                kwargs["storage_state"] = state
        _context = await _browser.new_context(**kwargs)
        await _context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

    return _context


# SQLite store, upsert helpers, and _VIDEO_COLUMNS now live in common.py
# (shared with youtube.py) — imported at module top.

# ---------------------------------------------------------------------------
# Login (shared impl used by both MCP tools and REST routes)
# ---------------------------------------------------------------------------


async def _login_status_impl() -> dict:
    if not common.has_browser_session("douyin"):
        return {"logged_in": False, "reason": "no saved session"}
    async with _lock:
        ctx = await _get_context(fresh=False)
        page = await ctx.new_page()
        try:
            await page.goto(DOUYIN_HOME, wait_until="domcontentloaded", timeout=20000)
            try:
                await page.wait_for_selector(LOGGED_IN_SELECTOR, timeout=8000)
                return {"logged_in": True}
            except PlaywrightTimeoutError:
                return {"logged_in": False, "reason": "session expired or selector stale"}
        finally:
            await page.close()


async def _login_start_impl() -> dict:
    global _login_qr
    async with _lock:
        _login_qr = None
        ctx = await _get_context(fresh=True)
        page = await ctx.new_page()
        try:
            return await _login_start_on_page(page)
        except BaseException:
            # A start that raised (goto timeout, QR never rendered) used to
            # leave the Douyin home page loaded in the idle browser until
            # the next login start replaced the context.
            try:
                await page.close()
            except Exception:
                pass
            raise


async def _login_start_on_page(page: Page) -> dict:
    global _login_page, _login_qr
    await page.goto(DOUYIN_HOME, wait_until="domcontentloaded", timeout=30000)

    title = await page.title()
    if "验证码" in title or "中间页" in title:
        await page.close()
        return {
            "status": "error",
            "reason": "captcha_wall",
            "message": (
                f"Douyin served a CAPTCHA interstitial (page title: {title!r}) instead of "
                "the app. This is server-side IP/fingerprint risk-control decided before any "
                "page JS runs — it is not a stale selector, and no client-side flag fixes it. "
                "Retry later, or run this container from a network Douyin treats as trusted "
                "(e.g. the same machine/network you normally browse Douyin from)."
            ),
        }

    try:
        await page.wait_for_selector(QR_SELECTOR, timeout=15000)
    except PlaywrightTimeoutError:
        login_trigger = page.get_by_text("登录", exact=False).first
        if await login_trigger.count():
            await login_trigger.click()
            await page.wait_for_selector(QR_SELECTOR, timeout=15000)
        else:
            await page.close()
            return {
                "status": "error",
                "reason": "stale_selector",
                "message": "Could not find the QR login element. Douyin's login markup "
                "may have changed — inspect the page and update QR_SELECTOR in douyin.py.",
            }

    # The QR is a Lottie animation that opens on a loading frame before
    # settling on the actual scannable pattern — wait_for_selector only
    # confirms the element exists, not that painting is done.
    qr_el = page.locator(QR_SELECTOR).first
    await page.wait_for_timeout(2500)
    _login_qr = await qr_el.screenshot()
    _login_page = page
    return {"status": "qr_ready", "qr_image_url": "/api/login/qr.png"}


def login_qr_image() -> Optional[bytes]:
    return _login_qr


async def _login_wait_impl(timeout_sec: int) -> dict:
    global _login_page, _login_qr
    async with _lock:
        if _login_page is None:
            return {"status": "error", "message": "Call douyin_login_start first."}
        page = _login_page
        try:
            await page.wait_for_selector(LOGGED_IN_SELECTOR, timeout=timeout_sec * 1000)
        except PlaywrightTimeoutError:
            return {"status": "timeout", "message": "QR code was not scanned in time. Call douyin_login_start again for a fresh code."}

        common.save_browser_session("douyin", await page.context.storage_state())
        _login_qr = None
        await page.close()
        _login_page = None
        return {"status": "success"}


async def _login_poll_impl() -> dict:
    """Single, cheap check against the already-open login page (if any) —
    for UI polling, unlike _login_wait_impl this never blocks."""
    global _login_page, _login_qr
    async with _lock:
        if _login_page is None:
            return {"logged_in": common.has_browser_session("douyin"), "in_progress": False}
        page = _login_page
        try:
            found = await page.locator(LOGGED_IN_SELECTOR).count() > 0
        except Exception:
            found = False
        if found:
            common.save_browser_session("douyin", await page.context.storage_state())
            _login_qr = None
            await page.close()
            _login_page = None
            return {"logged_in": True, "in_progress": False}
        return {"logged_in": False, "in_progress": True}


# ---------------------------------------------------------------------------
# Feed sync (shared impl)
# ---------------------------------------------------------------------------
#
# Confirmed 2026-07-28: the /follow page is a single-video story-style
# player (left sidebar of creators, one video at a time on the right), not a
# scrollable card grid — DOM scraping doesn't apply here. But the page loads
# its data from a real JSON API, `/aweme/v1/web/follow/feed/`, fired
# automatically on page load and again each time the "next video" arrow is
# clicked (client-side pagination via a cursor, no URL change). We intercept
# those responses instead of scraping the DOM: it's the actual data source,
# gives an exact `create_time` unix timestamp and a real shareable
# `share_url` per video. Clicking "next" repeatedly is what drives the
# pagination forward — a single page load only returns the first batch.


def _parse_feed_response(body: dict, out: dict) -> None:
    """Extract {aweme_id: video dict} from one follow/feed/ JSON response into out."""
    for entry in body.get("data", []) or []:
        aweme = entry.get("aweme")
        if not aweme or not aweme.get("aweme_id"):
            continue
        aweme_id = aweme["aweme_id"]
        if aweme_id in out:
            continue
        desc = (aweme.get("desc") or "").strip()
        share_url = (aweme.get("share_url") or "").split("?")[0]
        create_time = aweme.get("create_time")
        video_obj = aweme.get("video") or {}
        cover_list = (video_obj.get("cover") or {}).get("url_list") or []
        # play_addr_h264 is preferred for browser compatibility; play_addr
        # can be h265/bytevc1 depending on source, which not all browsers
        # decode. Both require a Referer: douyin.com header to fetch — see
        # /api/play/{id} proxy route, direct hotlinking 403s unlike covers.
        play_list = (video_obj.get("play_addr_h264") or video_obj.get("play_addr") or {}).get("url_list") or []
        out[aweme_id] = {
            "id": aweme_id,
            "url": share_url or f"https://www.douyin.com/video/{aweme_id}",
            "title": desc,
            "creator_id": (aweme.get("author") or {}).get("sec_uid"),
            "user": ((aweme.get("author") or {}).get("nickname") or "").strip(),
            "published_at": (
                time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(create_time))
                if create_time
                else ""
            ),
            "content": desc,
            "thumbnail_url": cover_list[0] if cover_list else "",
            "play_url": play_list[0] if play_list else "",
        }


CREATOR_LIST_SELECTOR = "ul.VifoXYqW li"


CREATOR_LIST_SCROLL_CONTAINER = "ul.VifoXYqW"  # .closest('.MkTWFeTR') is the actual scroller
CREATOR_LIST_MAX_SCROLLS = 30
CREATOR_LIST_SCROLL_WAIT_MS = 800
CREATOR_LIST_STALL_LIMIT = 3  # consecutive no-growth reads before giving up


async def _scroll_load_all_creators(page) -> None:
    """The sidebar only renders ~40 <li> at a time and lazily appends more
    as its container is scrolled (confirmed 2026-07-28: with 126 followed
    creators, only 40 were in the DOM until scrolled — it's append-only, not
    a windowed/virtualized list, so previously-rendered items stay put).

    Two things that look like reasonable first attempts don't work here:
    - Scrolling by a small fixed increment (e.g. +600px) doesn't reliably
      cross whatever internal threshold triggers the next batch to load —
      jump straight to `scrollHeight` (bottom) each time instead.
    - Breaking on the first no-growth read is too eager: the count can stay
      flat for one poll right after a scroll before the next batch renders.
      Requires CREATOR_LIST_STALL_LIMIT consecutive flat reads, not one.
    """
    stall = 0
    prev_count = -1
    for _ in range(CREATOR_LIST_MAX_SCROLLS):
        count = await page.locator(CREATOR_LIST_SELECTOR).count()
        if count == prev_count:
            stall += 1
            if stall >= CREATOR_LIST_STALL_LIMIT:
                break
        else:
            stall = 0
        prev_count = count
        try:
            await page.evaluate(
                """(sel) => {
                    const ul = document.querySelector(sel);
                    const scroller = ul && ul.closest('.MkTWFeTR');
                    if (scroller) scroller.scrollTop = scroller.scrollHeight;
                }""",
                CREATOR_LIST_SCROLL_CONTAINER,
            )
        except Exception:
            break
        await page.wait_for_timeout(CREATOR_LIST_SCROLL_WAIT_MS)


async def _scrape_creators(page) -> list[dict]:
    """Scrape the followed-creator sidebar on /follow: name, avatar, unread count.

    Confirmed 2026-07-28: each <li> has no href/user-id in its markup (it's
    a JS click handler, not a link) — name is used as the natural key. The
    unread badge ("N个作品未看") is a second line of text inside the same
    name div when present, absent otherwise.
    """
    await _scroll_load_all_creators(page)
    creators = []
    items = await page.locator(CREATOR_LIST_SELECTOR).all()
    for it in items:
        name_el = it.locator(".lEYk5unc").first
        if not await name_el.count():
            continue
        text = (await name_el.inner_text()).strip()
        if not text:
            continue
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        name = lines[0]
        unread = 0
        for line in lines[1:]:
            if "未看" in line:
                digits = "".join(ch for ch in line if ch.isdigit())
                unread = int(digits) if digits else 0
        avatar_el = it.locator("img").first
        avatar_src = await avatar_el.get_attribute("src") if await avatar_el.count() else ""
        if avatar_src and avatar_src.startswith("//"):
            avatar_src = "https:" + avatar_src
        creators.append({"name": name, "avatar_url": avatar_src or "", "unread_count": unread})
    return creators


async def _run_sync(limit: int) -> dict:
    if not common.has_browser_session("douyin"):
        return {"error": "Not logged in."}

    async with _lock:
        ctx = await _get_context(fresh=False)
        page = await ctx.new_page()
        items: dict[str, dict] = {}

        async def on_response(resp):
            if "/aweme/v1/web/follow/feed/" in resp.url:
                try:
                    body = await resp.json()
                except Exception:
                    return
                _parse_feed_response(body, items)

        page.on("response", on_response)

        try:
            await page.goto(FOLLOW_FEED_URL, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(5000)  # let the initial feed/ call land

            logged_in = await page.locator(LOGGED_IN_SELECTOR).count() > 0
            if not logged_in:
                return {"error": "Session looks logged out — log in again."}

            dismiss = page.get_by_text(SAVE_LOGIN_DIALOG_DISMISS_TEXT, exact=True).first
            if await dismiss.count():
                await dismiss.click()
                await page.wait_for_timeout(500)

            # From here on a failure must not throw away what was already
            # collected: the sidebar scrape and the next-arrow clicks only
            # add to it, and a sync that raises saves nothing and isn't
            # retried until the next day's slot.
            stopped_early = ""
            try:
                creators = await _scrape_creators(page)
            except PlaywrightError as e:
                _log.warning("Douyin sync: creator scrape failed, keeping the videos: %s", str(e).splitlines()[0])
                creators = []
                stopped_early = "creator scrape failed"

            if not items:
                # Creator inventory is valuable even when the video feed is empty.
                common.upsert_creators(creators, platform="douyin")
                return {
                    "creators": len(creators),
                    "error": "No feed items found. Douyin's follow-feed API "
                    "(/aweme/v1/web/follow/feed/) may have changed shape — "
                    "inspect a live response and update _parse_feed_response in server.py.",
                }

            next_btn = page.locator(NEXT_ARROW_SELECTOR).first
            clicks = 0
            max_clicks = min(limit, MAX_NEXT_CLICKS)
            try:
                while clicks < max_clicks:
                    if await next_btn.count() == 0:
                        break
                    classes = await next_btn.get_attribute("class") or ""
                    if "disabled" in classes:
                        break
                    await next_btn.click(timeout=NEXT_CLICK_TIMEOUT_MS)
                    clicks += 1
                    await page.wait_for_timeout(NEXT_CLICK_WAIT_MS)
            except PlaywrightError as e:
                # First line only: a click timeout carries its whole retry log.
                _log.warning(
                    "Douyin sync: stopped after %d next clicks, keeping %d videos: %s",
                    clicks, len(items), str(e).splitlines()[0],
                )
                stopped_early = f"next click failed after {clicks} clicks"
        finally:
            await page.close()

    common.upsert_creators(creators, platform="douyin")
    new_count, total = common.upsert_videos(list(items.values()), platform="douyin")
    result = {
        "fetched": len(items),
        "new": new_count,
        "total_in_db": total,
        "creators": len(creators),
    }
    if stopped_early:
        result["stopped_early"] = stopped_early
    return result


# Pace bulk backfill separately from interactive playback recovery.
REFETCH_WAIT_MS = 2500
PLAYBACK_DETAIL_TIMEOUT_SECONDS = 8


async def _refetch_play_url(page, video_id: str, wait_full: bool = False) -> bool:
    """Visits one video's own page (douyin.com/video/{id}), which triggers
    Douyin's aweme/detail API with full video data including play_addr, and
    writes it straight to that row — always overwrites, regardless of the
    row's current play_url. Shared by both _backfill_play_urls (rows that
    never got one) and _refresh_play_url (a row whose play_url is populated
    but its signed CDN token has since expired).

    wait_full=True always waits REFETCH_WAIT_MS on the page, which keeps
    the backfill loop's one-page-every-few-seconds pace towards Douyin."""
    play_url = ""
    cover_url = ""
    got_detail = asyncio.Event()

    async def on_response(resp):
        nonlocal play_url, cover_url
        if "aweme/detail" not in resp.url or got_detail.is_set():
            return
        try:
            body = await resp.json()
        except Exception:
            return
        aweme = (body or {}).get("aweme_detail") or {}
        if str(aweme.get("aweme_id")) != video_id:
            return
        video = aweme.get("video") or {}
        address = video.get("play_addr_h264") or video.get("play_addr") or {}
        urls = address.get("url_list") or []
        if urls and not got_detail.is_set():
            play_url = urls[0]
            covers = (video.get("cover") or {}).get("url_list") or []
            cover_url = covers[0] if covers else ""
            got_detail.set()

    page.on("response", on_response)
    try:
        try:
            await page.goto(
                f"https://www.douyin.com/video/{video_id}",
                wait_until="domcontentloaded",
                timeout=20000 if wait_full else 15000,
            )
        except PlaywrightTimeoutError:
            pass
        if wait_full:
            await page.wait_for_timeout(REFETCH_WAIT_MS)
        else:
            try:
                await asyncio.wait_for(got_detail.wait(), PLAYBACK_DETAIL_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                pass
    finally:
        page.remove_listener("response", on_response)

    if not play_url:
        return False
    conn = _db()
    conn.execute(
        "UPDATE videos SET play_url = ?, "
        "thumbnail_url = COALESCE(NULLIF(thumbnail_url, ''), ?) "
        "WHERE id = ?",
        (play_url, cover_url, video_id),
    )
    conn.commit()
    conn.close()
    return True


async def _backfill_play_urls(limit: int = 50) -> dict:
    """Fill in play_url for rows synced before that field existed.

    Confirmed 2026-07-28: `_run_sync`'s INSERT...ON CONFLICT backfill only
    fires opportunistically if a video happens to resurface in a future
    (non-deterministic) feed sync — most old rows never get one. This
    instead visits each missing video's own page directly via
    _refetch_play_url. Slower than a feed sync (one page load per video,
    ~2-3s each) — capped by `limit` per call, safe to call repeatedly until
    none remain.
    """
    if not common.has_browser_session("douyin"):
        return {"error": "Not logged in."}

    conn = _db()
    rows = conn.execute(
        "SELECT id FROM videos WHERE play_url IS NULL OR play_url = '' LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    if not rows:
        return {"attempted": 0, "updated": 0, "remaining": 0}

    updated = 0
    async with _lock:
        ctx = await _get_context(fresh=False)
        page = await ctx.new_page()
        try:
            for (video_id,) in rows:
                if await _refetch_play_url(page, video_id, wait_full=True):
                    updated += 1
        finally:
            await page.close()

    conn = _db()
    remaining = conn.execute(
        "SELECT COUNT(*) FROM videos WHERE play_url IS NULL OR play_url = ''"
    ).fetchone()[0]
    conn.close()
    return {"attempted": len(rows), "updated": updated, "remaining": remaining}


async def _refresh_play_url(video_id: str) -> dict:
    """Re-fetches a single video's play_url regardless of its current
    value — unlike _backfill_play_urls (which only targets rows that never
    got one), this is for a video whose signed CDN URL has since expired.

    Confirmed 2026-07-29: Douyin's play_addr URLs carry a short-lived signed
    token (~1 day, a `dy_q` unix-timestamp query param) — /api/play/{id}
    403s once that passes even though play_url is populated, which is a
    different failure mode than "never had a play_url" but the player's
    generic error handler couldn't previously tell them apart.
    """
    if not common.has_browser_session("douyin"):
        return {"error": "Not logged in."}
    async with _lock:
        ctx = await _get_context(fresh=False)
        page = await ctx.new_page()
        try:
            ok = await _refetch_play_url(page, video_id)
        finally:
            await page.close()
    return {"ok": ok}


# Best-effort — the follow button's text ("已关注") is used instead of a CSS
# class since Douyin's class names are build-hashed and unstable across
# deploys (see QR_SELECTOR's docstring for the same caveat); text content is
# more likely to survive a redesign, though still not guaranteed. UNVERIFIED
# against a live session at write time (2026-07-29) — if unfollowing
# silently reports failure, inspect a real followed creator's profile page
# with devtools and update these.
DOUYIN_FOLLOWED_BUTTON_SELECTOR = "button:has-text('已关注')"
DOUYIN_UNFOLLOW_CONFIRM_SELECTOR = "button:has-text('确定'), button:has-text('确认')"


async def _unfollow_douyin_creator(video_id: str) -> dict:
    """Unfollows this video's creator on Douyin — a real, hard-to-reverse
    action on the live account, not just a local DB change.

    We don't store a stable profile id for Douyin creators (the follow
    sidebar in _scrape_creators only ever captures a display name, no
    href/user-id — see its docstring), so this resolves the creator fresh
    from the video itself: visits the video's own page to intercept the
    aweme/detail response (same technique as _refetch_play_url) and reads
    author.sec_uid out of it, then navigates to that profile and clicks the
    real unfollow button. Reports {"ok": false} honestly (rather than
    assuming success from a click not erroring) if the button never
    disappears afterward.
    """
    if not common.has_browser_session("douyin"):
        return {"ok": False, "error": "Not logged in."}

    async with _lock:
        ctx = await _get_context(fresh=False)
        page = await ctx.new_page()
        try:
            detail = {}

            async def on_response(resp, _store=detail):
                if "aweme/detail" in resp.url:
                    try:
                        _store["body"] = await resp.json()
                    except Exception:
                        pass

            page.on("response", on_response)
            try:
                await page.goto(
                    f"https://www.douyin.com/video/{video_id}",
                    wait_until="domcontentloaded",
                    timeout=20000,
                )
                await page.wait_for_timeout(2500)
            except PlaywrightTimeoutError:
                pass
            finally:
                page.remove_listener("response", on_response)

            body = detail.get("body")
            aweme = (body or {}).get("aweme_detail") if body else None
            sec_uid = ((aweme or {}).get("author") or {}).get("sec_uid")
            if not sec_uid:
                return {"ok": False, "error": "Could not resolve the creator's profile from this video."}

            await page.goto(
                f"https://www.douyin.com/user/{sec_uid}", wait_until="domcontentloaded", timeout=20000
            )
            await page.wait_for_timeout(2000)

            follow_btn = page.locator(DOUYIN_FOLLOWED_BUTTON_SELECTOR).first
            try:
                await follow_btn.wait_for(state="visible", timeout=8000)
            except PlaywrightTimeoutError:
                return {
                    "ok": False,
                    "error": "Could not find a 'following' button on the creator's profile — "
                    "you may already not be following them, or Douyin's page layout changed.",
                }

            await follow_btn.click()
            try:
                confirm_btn = page.locator(DOUYIN_UNFOLLOW_CONFIRM_SELECTOR).first
                await confirm_btn.wait_for(state="visible", timeout=3000)
                await confirm_btn.click()
            except PlaywrightTimeoutError:
                pass  # no confirmation dialog appeared — fine, not every unfollow shows one

            await page.wait_for_timeout(1500)
            still_following = await page.locator(DOUYIN_FOLLOWED_BUTTON_SELECTOR).count()
            return {"ok": still_following == 0}
        finally:
            await page.close()
