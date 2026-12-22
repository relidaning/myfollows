"""Use the original video page in the existing platform browser."""
import asyncio
import logging
import re
from urllib.parse import parse_qs, urlsplit

import common
import douyin
import youtube

_log = logging.getLogger(__name__)


def target(platform, video_id):
    if platform == "youtube" and re.fullmatch(r"[\w-]{11}", video_id, re.ASCII):
        return "https://www.youtube.com/watch?v=" + video_id
    if platform == "douyin" and re.fullmatch(r"[0-9]{8,24}", video_id):
        return "https://www.douyin.com/video/" + video_id
    raise ValueError("Invalid video")


def check_target(page, platform, video_id):
    url = urlsplit(page.url)
    expected = urlsplit(target(platform, video_id))
    if (url.scheme != 'https' or url.netloc != expected.netloc or url.path != expected.path
            or platform == "youtube" and parse_qs(url.query).get("v") != [video_id]):
        raise ValueError("Video changed")


async def yt_rows(container):
    return await container.evaluate_all("""nodes => nodes.map(node => {
        const link=node.querySelector('#published-time-text a[href*="lc="]');
        return {id:link && new URL(link.href).searchParams.get('lc'),
                author:node.querySelector('#author-text')?.innerText.trim(),
                text:node.querySelector('#content-text')?.innerText.trim()};
    }).filter(c=>c.id && c.text).slice(0,50)""")


async def youtube_comments(page, video_id, text, parent):
    url = target("youtube", video_id)
    if parent:
        url += "&lc=" + parent
    await page.goto(url, wait_until="domcontentloaded")
    await page.locator('ytd-comments#comments').first.scroll_into_view_if_needed()
    threads = page.locator("ytd-comment-thread-renderer")
    if parent:
        await threads.first.wait_for(state="attached")
    elif not text:
        try:
            await threads.first.wait_for(state="attached", timeout=5000)
        except youtube.PlaywrightTimeoutError:
            # Allow a first comment on an empty discussion.
            await page.locator("#simplebox-placeholder").first.wait_for()
    if text:
        old_ids = {row["id"] for row in await yt_rows(threads)}
        await page.locator("#simplebox-placeholder").first.click()
        box = page.locator("ytd-commentbox #contenteditable-root[contenteditable=true]").first
        await box.click()
        await page.keyboard.insert_text(text)
        if (await box.inner_text()).strip() != text:
            return {"error": "Could not prepare this comment."}
        check_target(page, "youtube", video_id)
        # Only one submission. A missing confirmation must never trigger a retry.
        await page.locator("ytd-commentbox #submit-button button").first.click()
        for _ in range(24):
            for row in await yt_rows(threads):
                if row["text"] == text and row["id"] not in old_ids:
                    return {"posted": row}
            await asyncio.sleep(.5)
        return {"error": "Publication unconfirmed. Check YouTube before sending again."}
    if not parent:
        return {"comments": await yt_rows(threads)}
    thread = threads.filter(has=page.locator(f'#published-time-text a[href*="lc={parent}"]')).first
    rows = await yt_rows(thread)
    if not rows or rows[0]["id"] != parent:
        return {"error": "Could not locate the original comment."}
    replies = thread.locator("ytd-comment-replies-renderer")
    if await replies.count() and not await replies.locator("#content-text").count():
        # YouTube also renders a hidden legacy #more-replies control.
        expand = replies.locator("button:visible").first
        await expand.click()
        await replies.locator("#content-text").first.wait_for()
    return {"comments": await yt_rows(replies.locator('ytd-comment-view-model, ytd-comment-renderer'))}


def dy_row(item):
    return {"id": str(item.get("cid") or ""), "text": item.get("text") or "",
            "author": (item.get("user") or {}).get("nickname") or ""}


async def douyin_comments(page, video_id, text, parent):
    def matches(response, path, field, value):
        url = urlsplit(response.url)
        return (url.hostname == 'www.douyin.com' and url.path.endswith(path)
                and parse_qs(url.query).get(field) == [value])

    async with page.expect_response(lambda r: matches(r, '/comment/list/', 'aweme_id', video_id)) as result:
        await page.goto(target("douyin", video_id), wait_until="domcontentloaded")
    data = await (await result.value).json()
    if data.get("status_code") != 0:
        return {"error": "Douyin comments unavailable. Check the account or open the original video."}
    if text:
        box = page.locator('[data-e2e="comment-input"] [contenteditable=true], '
                           '[data-e2e="comment-input"][contenteditable=true], .DraftEditor-root [contenteditable=true]').first
        await box.click()
        await page.keyboard.insert_text(text)
        check_target(page, "douyin", video_id)
        async with page.expect_response(lambda r: urlsplit(r.url).hostname == 'www.douyin.com'
                                        and urlsplit(r.url).path.endswith('/comment/publish/')) as sent:
            await box.press("Enter")
        body = await (await sent.value).json()
        item = body.get("comment") or {}
        if (body.get("status_code") == 0 and item.get("cid") and item.get("text") == text
                and str(item.get("aweme_id")) == video_id):
            return {"posted": dy_row(item)}
        return {"error": "Publication unconfirmed. Check Douyin before sending again."}
    items = data.get("comments") or []
    if not parent:
        return {"comments": [dy_row(item) for item in items if item.get('cid')]}
    item = next((c for c in items if str(c.get("cid")) == parent), None)
    if not item:
        return {"error": "Thread outside the visible Douyin comments."}
    replies = item.get("reply_comment") or []
    if int(item.get("reply_comment_total") or 0) > len(replies):
        thread = page.locator('[data-e2e="comment-item"]').filter(has_text=item["text"])
        if await thread.count() == 1:
            async with page.expect_response(lambda r: matches(r, '/comment/list/reply/', 'comment_id', parent)) as result:
                await thread.get_by_text(re.compile("展开.*回复")).first.click()
            extra = await (await result.value).json()
            replies += extra.get("comments") or []
    return {"comments": [dy_row(reply) for reply in replies if reply.get("cid")]}


async def video_comments(platform: str, video_id: str, text: str = "", parent: str = "", key: str = "") -> dict:
    """Read a video discussion, publish one explicitly submitted comment, or read replies."""
    target(platform, video_id)
    if parent and not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", parent):
        raise ValueError("Invalid thread")
    if text and (parent or not text.strip() or len(text) > 500):
        raise ValueError("Invalid comment")
    yt = platform == 'youtube'
    if text and not common.comment_access(key):
        return {"error": "Invalid posting key."}
    if text and not common.has_browser_session(platform):
        return {"error": "Sign in to the platform first."}
    async with (youtube._headless_lock if yt else douyin._lock):
        ctx = await (youtube._get_headless_context(False) if yt else douyin._get_context(False))
        page = await ctx.new_page()
        page.set_default_timeout(15000)
        try:
            handler = youtube_comments if yt else douyin_comments
            return await asyncio.wait_for(handler(page, video_id, text, parent), timeout=55)
        except Exception as exc:
            _log.warning("Discussion platform=%s publish=%s failure=%s", platform, bool(text), type(exc).__name__)
            return {"error": "Publication unconfirmed. Check the original before resending." if text else
                    "Comments unavailable. Check your login or open the original video."}
        finally:
            await page.close()
