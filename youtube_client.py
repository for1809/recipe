"""YouTube channel resolution and video discovery.

We avoid the YouTube Data API entirely:
  - Channel ID is extracted by fetching the channel page once.
  - Recent videos are listed via yt-dlp (reliable across YouTube's frequent
    HTML/RSS changes).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import requests
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# YouTube renames these keys occasionally — try them all.
CHANNEL_ID_PATTERNS = [
    re.compile(r'"channelId":"(UC[\w-]{20,24})"'),
    re.compile(r'"externalId":"(UC[\w-]{20,24})"'),
    re.compile(r'"externalChannelId":"(UC[\w-]{20,24})"'),
    re.compile(r'"browseId":"(UC[\w-]{20,24})"'),
    re.compile(r'<meta itemprop="identifier" content="(UC[\w-]{20,24})"'),
    re.compile(r'<meta itemprop="channelId" content="(UC[\w-]{20,24})"'),
    re.compile(r'/channel/(UC[\w-]{20,24})'),
]
CHANNEL_NAME_PATTERNS = [
    re.compile(r'<meta property="og:title" content="([^"]+)"', re.IGNORECASE),
    re.compile(r'<meta name="title" content="([^"]+)"', re.IGNORECASE),
    re.compile(r'<meta itemprop="name" content="([^"]+)"', re.IGNORECASE),
    re.compile(r'<title>([^<]+?)(?:\s+-\s+YouTube)?</title>', re.IGNORECASE),
]
HANDLE_RE = re.compile(r'"canonicalBaseUrl":"/(@[\w._-]+)"')


@dataclass
class ResolvedChannel:
    """Either a YouTube channel or a playlist that we'll treat like a 'source'."""
    channel_id: str           # UC… for channels, PL…/OL… for playlists
    name: str
    handle: str | None
    url: str
    kind: str = "channel"     # 'channel' | 'playlist'


@dataclass
class FeedVideo:
    video_id: str
    title: str
    url: str
    published: str | None   # ISO8601
    thumbnail: str | None


def resolve_channel(input_str: str) -> ResolvedChannel:
    """Accepts a channel URL, @handle, UC channel id, playlist URL, or PL playlist id."""
    s = input_str.strip()

    api_key = os.environ.get("YOUTUBE_API_KEY")
    if api_key:
        return _resolve_channel_via_api(s, api_key)

    if _looks_like_playlist(s):
        return _resolve_playlist(s)

    if re.fullmatch(r"UC[\w-]{20,24}", s):
        return _fetch_channel_meta(f"https://www.youtube.com/channel/{s}")

    if s.startswith("@"):
        return _fetch_channel_meta(f"https://www.youtube.com/{s}")

    parsed = urlparse(s if "://" in s else f"https://{s}")
    if not parsed.netloc:
        raise ValueError(f"Cannot parse channel input: {input_str!r}")

    return _fetch_channel_meta(parsed.geturl())


def _looks_like_playlist(s: str) -> bool:
    if "list=" in s and "watch?v=" not in s:  # pure playlist URL, not a video w/ list
        return True
    if "/playlist" in s:
        return True
    if re.fullmatch(r"(?:PL|OL|FL|UU|RD|LL)[\w-]+", s):
        return True
    return False


def _extract_playlist_id(s: str) -> str:
    if re.fullmatch(r"(?:PL|OL|FL|UU|RD|LL)[\w-]+", s):
        return s
    m = re.search(r"[?&]list=([\w-]+)", s)
    if m:
        return m.group(1)
    raise ValueError(f"Could not extract playlist id from: {s!r}")


def _resolve_playlist(input_str: str) -> ResolvedChannel:
    playlist_id = _extract_playlist_id(input_str)
    url = f"https://www.youtube.com/playlist?list={playlist_id}"
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": 1,            # we only need metadata at this stage
        "ignoreerrors": True,
        "extractor_args": {"youtube": {"lang": ["ko"]}},
        "http_headers": {"Accept-Language": "ko-KR,ko;q=0.9"},
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as e:
        raise RuntimeError(f"yt-dlp가 재생목록을 가져오지 못했습니다: {e}") from e

    if not info:
        raise RuntimeError(f"재생목록 정보가 비어 있습니다: {url}")

    title = info.get("title") or playlist_id

    return ResolvedChannel(
        channel_id=playlist_id,
        name=title,
        handle=None,
        url=url,
        kind="playlist",
    )


def _fetch_channel_meta(url: str) -> ResolvedChannel:
    resp = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"},
        timeout=15,
    )
    resp.raise_for_status()
    html = resp.text

    channel_id = None
    for pat in CHANNEL_ID_PATTERNS:
        m = pat.search(html)
        if m:
            channel_id = m.group(1)
            break
    if not channel_id:
        raise RuntimeError(f"Could not find channelId on page: {url}")

    name = channel_id
    for pat in CHANNEL_NAME_PATTERNS:
        m = pat.search(html)
        if m:
            name = m.group(1).strip()
            break

    handle_match = HANDLE_RE.search(html)
    handle = handle_match.group(1) if handle_match else None

    canonical = f"https://www.youtube.com/{handle}" if handle else f"https://www.youtube.com/channel/{channel_id}"
    return ResolvedChannel(channel_id=channel_id, name=name, handle=handle, url=canonical)


def fetch_recent_videos(
    channel_id: str,
    max_count: int = 30,
    korean_only: bool = True,
    kind: str = "channel",
) -> list[FeedVideo]:
    """Returns the most recent videos for a channel or playlist.

    Backend priority:
      1. YouTube Data API v3 (if YOUTUBE_API_KEY env var set) — only hits
         googleapis.com, works through PythonAnywhere's free-tier whitelist.
      2. yt-dlp (richest data, but uses many YouTube subdomains).
      3. HTML scraping fallback (only hits youtube.com directly).

    Forces YouTube to return Korean titles (lang=ko) so we don't get the
    auto-translated English titles. When ``korean_only`` is True, drops any
    video whose title contains no Hangul (e.g. English-only collabs).
    """
    api_key = os.environ.get("YOUTUBE_API_KEY")
    if api_key:
        return _fetch_via_api(channel_id, kind, max_count, korean_only, api_key)

    backend = os.environ.get("YT_BACKEND", "auto").lower()

    if backend != "scrape":
        try:
            return _fetch_via_ytdlp(channel_id, max_count, korean_only, kind)
        except Exception as e:
            if backend == "ytdlp" or not _is_network_blocked_error(e):
                raise

    return _fetch_via_scrape(channel_id, max_count, korean_only, kind)


def _fetch_via_ytdlp(channel_id, max_count, korean_only, kind) -> list[FeedVideo]:
    if kind == "playlist":
        url = f"https://www.youtube.com/playlist?list={channel_id}"
    else:
        url = f"https://www.youtube.com/channel/{channel_id}/videos"
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "playlistend": max_count,
        "ignoreerrors": True,
        "extractor_args": {"youtube": {"lang": ["ko"]}},
        "http_headers": {"Accept-Language": "ko-KR,ko;q=0.9"},
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as e:
        raise RuntimeError(f"yt-dlp가 채널 영상을 가져오지 못했습니다: {e}") from e

    entries = info.get("entries") or [] if info else []
    videos: list[FeedVideo] = []
    for entry in entries:
        if not entry:
            continue
        vid = entry.get("id")
        if not vid:
            continue
        title = entry.get("title") or "(제목 없음)"
        if korean_only and not _has_hangul(title):
            continue
        videos.append(FeedVideo(
            video_id=vid,
            title=title,
            url=entry.get("url") or f"https://www.youtube.com/watch?v={vid}",
            published=_iso_from_timestamp(entry.get("timestamp")),
            thumbnail=_pick_thumbnail(entry) or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        ))
    return videos


def _fetch_via_scrape(channel_id, max_count, korean_only, kind) -> list[FeedVideo]:
    """HTML scraping fallback. Only hits public youtube.com pages — works
    through restrictive proxies like PythonAnywhere's free-tier whitelist."""
    if kind == "playlist":
        url = f"https://www.youtube.com/playlist?list={channel_id}"
    else:
        url = f"https://www.youtube.com/channel/{channel_id}/videos"

    resp = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ko-KR,ko;q=0.9"},
        timeout=30,
    )
    resp.raise_for_status()

    data = _extract_initial_data(resp.text)
    if not data:
        return []

    seen: set[str] = set()
    videos: list[FeedVideo] = []
    for info in _walk_video_renderers(data, max_count * 2):
        vid = info["video_id"]
        if vid in seen:
            continue
        seen.add(vid)
        if korean_only and not _has_hangul(info["title"]):
            continue
        videos.append(FeedVideo(**info))
        if len(videos) >= max_count:
            break
    return videos


def _is_network_blocked_error(err: Exception) -> bool:
    msg = str(err).lower()
    return any(s in msg for s in ("proxy", "tunnel", "403 forbidden", "connection refused"))


def _extract_initial_data(html: str) -> dict | None:
    """Pull the ytInitialData JSON blob embedded in any YouTube page."""
    patterns = [
        r"var\s+ytInitialData\s*=\s*(\{.+?\})\s*;\s*</script>",
        r'window\["ytInitialData"\]\s*=\s*(\{.+?\})\s*;\s*</script>',
    ]
    for pat in patterns:
        m = re.search(pat, html, re.DOTALL)
        if not m:
            continue
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
    return None


def _walk_video_renderers(obj, limit: int):
    """Walk any nested structure and yield video info dicts.

    YouTube's HTML uses two coexisting shapes:
      - ``videoRenderer`` family (older, on /playlist pages and many surfaces)
      - ``lockupViewModel`` (newer, on /channel/.../videos as of 2024+)
    """
    legacy_keys = {
        "videoRenderer",
        "playlistVideoRenderer",
        "gridVideoRenderer",
        "compactVideoRenderer",
    }
    stack = [obj]
    yielded = 0
    while stack and yielded < limit:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k in legacy_keys and isinstance(v, dict):
                    info = _legacy_renderer_to_info(v)
                    if info:
                        yield info
                        yielded += 1
                        if yielded >= limit:
                            return
                elif k == "lockupViewModel" and isinstance(v, dict):
                    info = _lockup_to_info(v)
                    if info:
                        yield info
                        yielded += 1
                        if yielded >= limit:
                            return
                else:
                    if isinstance(v, (dict, list)):
                        stack.append(v)
        elif isinstance(cur, list):
            for item in reversed(cur):
                if isinstance(item, (dict, list)):
                    stack.append(item)


def _legacy_renderer_to_info(renderer: dict) -> dict | None:
    vid = renderer.get("videoId")
    if not vid:
        return None
    title = ""
    t = renderer.get("title")
    if isinstance(t, dict):
        if "runs" in t:
            title = "".join(r.get("text", "") for r in t["runs"] if isinstance(r, dict))
        elif "simpleText" in t:
            title = t["simpleText"]
    thumbs = (renderer.get("thumbnail") or {}).get("thumbnails") or []
    thumbnail = thumbs[-1].get("url") if thumbs else None
    return _video_info(vid, title, thumbnail)


def _lockup_to_info(lockup: dict) -> dict | None:
    if lockup.get("contentType") and lockup.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
        return None
    vid = lockup.get("contentId")
    if not vid or len(vid) != 11:
        return None
    title = ""
    metadata_view = (
        (lockup.get("metadata") or {}).get("lockupMetadataViewModel")
        or (lockup.get("metadata") or {}).get("videoMetadataViewModel")
        or {}
    )
    title_obj = metadata_view.get("title") or {}
    if isinstance(title_obj, dict):
        title = title_obj.get("content") or ""
    sources = (
        ((lockup.get("contentImage") or {}).get("thumbnailViewModel") or {}).get("image", {}).get("sources")
        or []
    )
    thumbnail = sources[-1].get("url") if sources else None
    return _video_info(vid, title, thumbnail)


def _video_info(vid: str, title: str, thumbnail: str | None) -> dict:
    return {
        "video_id": vid,
        "title": title or "(제목 없음)",
        "url": f"https://www.youtube.com/watch?v={vid}",
        "published": None,
        "thumbnail": thumbnail or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
    }


def _has_hangul(text: str) -> bool:
    return any("가" <= ch <= "힯" or "㄰" <= ch <= "㆏" for ch in text)


@dataclass
class ResolvedVideo:
    video_id: str
    title: str
    url: str
    thumbnail: str | None
    published: str | None
    # The channel that uploaded the video — used to attach it to a source row.
    channel_id: str
    channel_name: str
    channel_handle: str | None
    channel_url: str


def resolve_video(input_str: str) -> ResolvedVideo:
    """Extract enough metadata from a single video URL to attach it to a channel.

    Same backend priority as ``fetch_recent_videos``: YouTube Data API → yt-dlp
    → oEmbed scraping fallback.
    """
    api_key = os.environ.get("YOUTUBE_API_KEY")
    if api_key:
        return _resolve_video_via_api(input_str, api_key)

    backend = os.environ.get("YT_BACKEND", "auto").lower()

    if backend != "scrape":
        try:
            return _resolve_video_via_ytdlp(input_str)
        except Exception as e:
            if backend == "ytdlp" or not _is_network_blocked_error(e):
                raise

    return _resolve_video_via_oembed(input_str)


def _resolve_video_via_ytdlp(input_str: str) -> ResolvedVideo:
    s = input_str.strip()
    video_id = _extract_video_id(s)
    url = f"https://www.youtube.com/watch?v={video_id}" if video_id else s

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extractor_args": {"youtube": {"lang": ["ko"]}},
        "http_headers": {"Accept-Language": "ko-KR,ko;q=0.9"},
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
    except DownloadError as e:
        raise RuntimeError(f"yt-dlp가 영상 정보를 가져오지 못했습니다: {e}") from e

    if not info:
        raise RuntimeError(f"영상 정보가 비어 있습니다: {url}")

    vid = info.get("id") or video_id
    if not vid:
        raise RuntimeError(f"video_id를 찾지 못했습니다: {input_str!r}")

    chan_id = info.get("channel_id") or ""
    chan_name = info.get("channel") or info.get("uploader") or chan_id
    handle = info.get("uploader_id")
    if handle and not handle.startswith("@"):
        handle = f"@{handle}"
    chan_url = info.get("channel_url") or (
        f"https://www.youtube.com/{handle}" if handle else f"https://www.youtube.com/channel/{chan_id}"
    )

    upload_date = info.get("upload_date")  # YYYYMMDD
    published = None
    if upload_date and len(upload_date) == 8:
        published = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}T00:00:00+00:00"

    return ResolvedVideo(
        video_id=vid,
        title=info.get("title") or "(제목 없음)",
        url=info.get("webpage_url") or url,
        thumbnail=info.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        published=published,
        channel_id=chan_id,
        channel_name=chan_name,
        channel_handle=handle,
        channel_url=chan_url,
    )


def _resolve_video_via_oembed(input_str: str) -> ResolvedVideo:
    """Fallback that only hits youtube.com (whitelisted on PythonAnywhere)."""
    video_id = _extract_video_id(input_str.strip())
    if not video_id:
        raise RuntimeError(f"video_id를 찾지 못했습니다: {input_str!r}")

    canonical = f"https://www.youtube.com/watch?v={video_id}"
    oembed = f"https://www.youtube.com/oembed?url={canonical}&format=json"

    resp = requests.get(
        oembed,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ko-KR,ko;q=0.9"},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()

    title = data.get("title") or "(제목 없음)"
    author_url = data.get("author_url") or ""
    thumbnail = data.get("thumbnail_url") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

    if author_url:
        chan = _fetch_channel_meta(author_url)
        chan_id, chan_name, chan_handle, chan_url = chan.channel_id, chan.name, chan.handle, chan.url
    else:
        chan_id = chan_name = ""
        chan_handle = None
        chan_url = canonical

    return ResolvedVideo(
        video_id=video_id,
        title=title,
        url=canonical,
        thumbnail=thumbnail,
        published=None,
        channel_id=chan_id,
        channel_name=chan_name,
        channel_handle=chan_handle,
        channel_url=chan_url,
    )


def _extract_video_id(s: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([\w-]{11})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[\w-]{11}", s):
        return s
    return None


def looks_like_video(s: str) -> bool:
    return _extract_video_id(s) is not None and not _looks_like_playlist(s)


def looks_like_playlist(s: str) -> bool:
    return _looks_like_playlist(s)


# ---- YouTube Data API v3 backend (googleapis.com) ---------------------------
# Used when YOUTUBE_API_KEY is set — required on hosts whose proxies whitelist
# googleapis.com but not youtube.com (PythonAnywhere free tier).

_API_BASE = "https://www.googleapis.com/youtube/v3"


def _api_get(endpoint: str, params: dict, api_key: str) -> dict:
    p = dict(params)
    p["key"] = api_key
    resp = requests.get(f"{_API_BASE}/{endpoint}", params=p, timeout=30)
    if resp.status_code != 200:
        raise RuntimeError(
            f"YouTube Data API {endpoint} 오류 {resp.status_code}: {resp.text[:300]}"
        )
    return resp.json()


def _resolve_channel_via_api(input_str: str, api_key: str) -> ResolvedChannel:
    s = input_str.strip()

    if _looks_like_playlist(s):
        pid = _extract_playlist_id(s)
        data = _api_get("playlists", {"id": pid, "part": "snippet"}, api_key)
        items = data.get("items") or []
        if not items:
            raise RuntimeError(f"재생목록을 찾을 수 없습니다: {pid}")
        snip = items[0]["snippet"]
        return ResolvedChannel(
            channel_id=pid,
            name=snip.get("title") or pid,
            handle=None,
            url=f"https://www.youtube.com/playlist?list={pid}",
            kind="playlist",
        )

    channel_id, handle = _parse_channel_ref(s)

    params: dict
    if channel_id:
        params = {"id": channel_id, "part": "snippet"}
    elif handle:
        params = {"forHandle": handle, "part": "snippet"}
    else:
        raise ValueError(f"채널 식별자를 찾지 못했습니다: {input_str!r}")

    data = _api_get("channels", params, api_key)
    items = data.get("items") or []
    if not items:
        raise RuntimeError(f"채널을 찾을 수 없습니다: {input_str!r}")

    item = items[0]
    snip = item["snippet"]
    cid = item["id"]
    custom = snip.get("customUrl")
    if custom and not custom.startswith("@"):
        custom = f"@{custom}"
    return ResolvedChannel(
        channel_id=cid,
        name=snip.get("title") or cid,
        handle=custom,
        url=f"https://www.youtube.com/{custom}" if custom else f"https://www.youtube.com/channel/{cid}",
        kind="channel",
    )


def _parse_channel_ref(s: str) -> tuple[str | None, str | None]:
    """Returns (channel_id, handle) — exactly one of them is non-None."""
    if re.fullmatch(r"UC[\w-]{20,24}", s):
        return s, None
    if s.startswith("@"):
        return None, s
    parsed = urlparse(s if "://" in s else f"https://{s}")
    path = parsed.path or ""
    m = re.match(r"/channel/(UC[\w-]{20,24})", path)
    if m:
        return m.group(1), None
    m = re.match(r"/(@[\w._-]+)", path)
    if m:
        return None, m.group(1)
    raise ValueError(f"Cannot parse channel input: {s!r}")


def _fetch_via_api(
    channel_id: str,
    kind: str,
    max_count: int,
    korean_only: bool,
    api_key: str,
) -> list[FeedVideo]:
    if kind == "playlist":
        playlist_id = channel_id
    else:
        if not channel_id.startswith("UC"):
            raise ValueError(f"Channel id must start with UC: {channel_id}")
        # Each YouTube channel's "uploads" auto-playlist id is UC… → UU…
        playlist_id = "UU" + channel_id[2:]

    videos: list[FeedVideo] = []
    page_token: str | None = None
    while len(videos) < max_count:
        params = {
            "playlistId": playlist_id,
            "part": "snippet",
            "maxResults": min(50, max_count - len(videos)),
        }
        if page_token:
            params["pageToken"] = page_token
        data = _api_get("playlistItems", params, api_key)

        for item in data.get("items", []):
            snip = item.get("snippet", {})
            rid = snip.get("resourceId", {}) or {}
            vid = rid.get("videoId")
            if not vid:
                continue
            title = snip.get("title") or "(제목 없음)"
            if korean_only and not _has_hangul(title):
                continue
            thumbs = snip.get("thumbnails", {}) or {}
            thumb_url = (
                (thumbs.get("maxres") or thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {})
                .get("url")
            )
            videos.append(FeedVideo(
                video_id=vid,
                title=title,
                url=f"https://www.youtube.com/watch?v={vid}",
                published=snip.get("publishedAt"),
                thumbnail=thumb_url or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            ))
            if len(videos) >= max_count:
                break

        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return videos


def _resolve_video_via_api(input_str: str, api_key: str) -> ResolvedVideo:
    video_id = _extract_video_id(input_str.strip())
    if not video_id:
        raise RuntimeError(f"video_id를 찾지 못했습니다: {input_str!r}")

    data = _api_get("videos", {"id": video_id, "part": "snippet"}, api_key)
    items = data.get("items") or []
    if not items:
        raise RuntimeError(f"영상을 찾을 수 없습니다: {video_id}")

    snip = items[0]["snippet"]
    chan_id = snip.get("channelId") or ""

    chan_name = snip.get("channelTitle") or chan_id
    handle = None
    chan_url = f"https://www.youtube.com/channel/{chan_id}" if chan_id else ""

    if chan_id:
        try:
            chan_data = _api_get("channels", {"id": chan_id, "part": "snippet"}, api_key)
            chan_items = chan_data.get("items") or []
            if chan_items:
                csnip = chan_items[0]["snippet"]
                handle = csnip.get("customUrl")
                if handle and not handle.startswith("@"):
                    handle = f"@{handle}"
                chan_name = csnip.get("title") or chan_name
                if handle:
                    chan_url = f"https://www.youtube.com/{handle}"
        except Exception:
            pass

    thumbs = snip.get("thumbnails", {}) or {}
    thumbnail = (
        (thumbs.get("maxres") or thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {})
        .get("url")
    )

    return ResolvedVideo(
        video_id=video_id,
        title=snip.get("title") or "(제목 없음)",
        url=f"https://www.youtube.com/watch?v={video_id}",
        thumbnail=thumbnail or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        published=snip.get("publishedAt"),
        channel_id=chan_id,
        channel_name=chan_name,
        channel_handle=handle,
        channel_url=chan_url,
    )


def _iso_from_timestamp(ts) -> str | None:
    if not ts:
        return None
    try:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
    except (ValueError, TypeError, OSError):
        return None


def _pick_thumbnail(entry: dict) -> str | None:
    thumbs = entry.get("thumbnails") or []
    if not thumbs:
        return entry.get("thumbnail")
    # Prefer the largest by width.
    thumbs_sorted = sorted(thumbs, key=lambda t: t.get("width") or 0, reverse=True)
    return thumbs_sorted[0].get("url") if thumbs_sorted else None
