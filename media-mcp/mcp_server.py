"""MCP tools that own the Douyin and YouTube browser sessions."""

import logging

from fastmcp import FastMCP
from starlette.responses import JSONResponse

import douyin
import runtime
import youtube

mcp = FastMCP("myfollows")


@mcp.custom_route("/health", methods=["GET"])
async def health(request):
    return JSONResponse({"status": "ok"})


@mcp.tool()
async def douyin_login_status() -> dict:
    """Check whether a saved Douyin session exists and is still valid."""
    return await douyin._login_status_impl()


@mcp.tool()
async def douyin_login_start() -> dict:
    """Open douyin.com and save a screenshot of the login QR code.

    Send the image at the returned path to the user (e.g. via SendUserFile,
    or open it directly if this host has a display) so they can scan it
    with the Douyin app. Follow up with douyin_login_wait() once the user
    confirms they scanned it. Prefer telling the user to just open the UI
    at http://localhost:8082/ instead — it handles the QR display and
    polling itself.
    """
    return await douyin._login_start_impl()


@mcp.tool()
async def douyin_login_wait(timeout_sec: int = 90) -> dict:
    """Wait for the user to finish scanning the QR code, then persist the session."""
    return await douyin._login_wait_impl(timeout_sec)


@mcp.tool()
async def douyin_sync_feed(limit: int = 30) -> dict:
    """Fetch recent videos from followed creators into the local video database.

    Returns a summary ({fetched, new, total_in_db}), not the full video
    list — browsing and marking watched happens in the UI at
    http://localhost:8082/, not through Claude. Videos about drawing/
    painting or gym/workout are auto-tagged and hidden from the UI's default
    view (see common.py).
    """
    return await douyin._run_sync(limit)


@mcp.tool()
async def douyin_backfill_play_urls(limit: int = 50) -> dict:
    """Fetch playable video links for older rows synced before that field existed.

    One page load per video (~2-3s each) — call repeatedly (it's capped by
    `limit`) until `remaining` is 0. Videos without a play_url show a
    fallback message in the UI instead of playing inline.
    """
    return await douyin._backfill_play_urls(limit)


@mcp.tool()
async def youtube_login_status() -> dict:
    """Check whether a saved YouTube/Google session exists and is still valid."""
    return await youtube.login_status()


@mcp.tool()
async def youtube_login_start() -> dict:
    """Open an interactive Chromium window at Google sign-in, directly on
    the host's own desktop.

    Returns {"status": "window_opened"} — tell the user a real browser
    window just opened on their desktop and to log in there themselves;
    automated credential entry is not attempted since Google blocks it.
    Follow up with youtube_login_wait() once they say they're done.
    """
    return await youtube.login_start()


@mcp.tool()
async def youtube_login_wait(timeout_sec: int = 180) -> dict:
    """Wait for the user to finish the interactive Google login, then persist the session."""
    return await youtube.login_wait(timeout_sec)


@mcp.tool()
async def youtube_sync_feed(limit: int = 30) -> dict:
    """Fetch recently published videos from YouTube subscriptions into the local video database.

    Reads https://www.youtube.com/feed/subscriptions (already newest-first).
    Returns a summary ({fetched, new, total_in_db}), not the full video list
    — browsing happens in the UI at http://localhost:8082/.
    """
    return await youtube.sync(limit)


# Browser operations used by the web service via the same MCP connection.
mcp.tool(douyin._login_poll_impl, name="douyin_login_poll")
mcp.tool(douyin._refresh_play_url, name="douyin_refresh_play_url")
mcp.tool(douyin._unfollow_douyin_creator, name="douyin_unfollow_creator")
mcp.tool(youtube.video_text, name="youtube_video_text")
mcp.tool(youtube.login_poll, name="youtube_login_poll")
mcp.tool(youtube.reload_session, name="youtube_reload_session")
mcp.tool(youtube.unsubscribe, name="youtube_unsubscribe")


if __name__ == "__main__":
    runtime.configure_logging()
    logging.getLogger(__name__).info("Application started (MCP)")
    mcp.run(transport="http", host=runtime.MCP_HOST, port=runtime.MCP_PORT)
