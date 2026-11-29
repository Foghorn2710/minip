"""Fetch a channel's latest videos with the YouTube Data API (used by the invoice page)."""

import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = "https://www.googleapis.com/youtube/v3"
DEFAULT_HANDLE = os.environ.get("YOUTUBE_HANDLE", "MCG_live")
HANDLE_RE = re.compile(r"^[A-Za-z0-9._-]{1,50}$")


class YouTubeError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _get(path: str, params: dict) -> dict:
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            reason = json.load(e)["error"]["errors"][0]["reason"]
        except Exception:  # noqa: BLE001
            reason = ""
        if reason in ("quotaExceeded", "dailyLimitExceeded"):
            raise YouTubeError("The YouTube API quota is used up for today. Try again tomorrow.") from e
        if e.code in (400, 403) and reason in ("keyInvalid", "API_KEY_INVALID", "forbidden", "accessNotConfigured"):
            raise YouTubeError("The YouTube API key was rejected. Check YOUTUBE_API_KEY and that the YouTube Data API v3 is enabled.") from e
        raise YouTubeError(f"YouTube API error ({e.code}).") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise YouTubeError("Could not reach YouTube. Check your internet connection.") from e


def recent_videos(handle: str | None = None, limit: int = 15) -> dict:
    key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if not key:
        raise YouTubeError("YouTube import is off. Set the YOUTUBE_API_KEY environment variable and restart the server.", 503)
    handle = (handle or DEFAULT_HANDLE).lstrip("@")
    if not HANDLE_RE.match(handle):
        raise YouTubeError("That channel handle looks invalid.", 400)

    ch = _get("channels", {"key": key, "forHandle": handle, "part": "id"})
    if not ch.get("items"):
        raise YouTubeError(f"Channel @{handle} was not found.", 404)
    channel_id = ch["items"][0]["id"]

    res = _get("search", {
        "key": key, "channelId": channel_id, "part": "snippet",
        "order": "date", "maxResults": max(1, min(limit, 50)), "type": "video",
    })
    videos = [
        {"id": it["id"]["videoId"], "title": html.unescape(it["snippet"]["title"]), "published": it["snippet"]["publishedAt"][:10]}
        for it in res.get("items", [])
        if it.get("id", {}).get("videoId")
    ]
    return {"channel": handle, "videos": videos}
