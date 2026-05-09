"""Fetch new videos from registered channels and analyze them with Gemini.

Usage:
    python ingest.py                # all channels, all new videos
    python ingest.py --channel 2    # only one channel (by db id)
    python ingest.py --url https://www.youtube.com/watch?v=...   # single video into channel 2
    python ingest.py --retry        # retry videos that previously failed
    python ingest.py --dry-run      # only show what would be processed
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback

from dotenv import load_dotenv

import db
from gemini_client import GeminiConfig, extract_recipe, load_config
from youtube_client import fetch_recent_videos, resolve_channel


def discover_pending_for_channel(channel_pk: int, channel_id: str, kind: str = "channel") -> int:
    """Pull recent videos, insert new ones as 'pending'. Returns count inserted."""
    videos = fetch_recent_videos(channel_id, kind=kind)
    inserted = 0
    for v in videos:
        if db.video_exists(v.video_id):
            continue
        db.insert_pending_recipe(
            channel_pk=channel_pk,
            video_id=v.video_id,
            video_url=v.url,
            video_title=v.title,
            thumbnail_url=v.thumbnail,
            published_at=v.published,
        )
        inserted += 1
    return inserted


def process_one(recipe_row, cfg: GeminiConfig) -> str:
    """Run Gemini on a pending recipe row. Returns status: 'done'/'not_recipe'/'failed'."""
    video_url = recipe_row["video_url"]
    rid = recipe_row["id"]
    title = recipe_row["video_title"]
    print(f"  [{rid}] 분석 중: {title[:60]}")
    try:
        data = extract_recipe(video_url, cfg)
    except Exception as e:
        traceback.print_exc()
        db.mark_recipe_failed(rid, str(e), status="failed")
        return "failed"

    if not data.get("is_recipe") or not data.get("ingredients") or not data.get("steps"):
        db.mark_recipe_failed(rid, "레시피 영상이 아니거나 재료/단계가 비어있음", status="not_recipe")
        return "not_recipe"

    db.save_extracted_recipe(rid, data)
    return "done"


def run(channel_pk: int | None, retry: bool, dry_run: bool, limit: int | None = None) -> int:
    db.init_db()
    load_dotenv()

    channels = db.list_channels()
    if channel_pk is not None:
        channels = [c for c in channels if c["id"] == channel_pk]
        if not channels:
            print(f"id={channel_pk} 채널이 없습니다.", file=sys.stderr)
            return 1
    if not channels:
        print("등록된 채널이 없습니다. 먼저 `python add_channel.py <URL>`로 등록하세요.")
        return 1

    print(f"등록된 소스 {len(channels)}개에서 신규 영상 검색...")
    total_new = 0
    for c in channels:
        kind = c["kind"] if "kind" in c.keys() else "channel"
        n = discover_pending_for_channel(c["id"], c["channel_id"], kind=kind)
        if n:
            print(f"  [{c['name']}] 신규 {n}개")
        total_new += n

    if retry:
        with db.connect() as con:
            con.execute("UPDATE recipes SET status = 'pending' WHERE status = 'failed'")

    pending = db.list_pending_recipes()
    if channel_pk is not None:
        pending = [p for p in pending if p["channel_pk"] == channel_pk]
    if limit is not None and limit > 0:
        pending = pending[:limit]

    if not pending:
        print("처리할 영상이 없습니다.")
        return 0

    print(f"\n총 {len(pending)}개 영상을 Gemini로 분석합니다.")
    if dry_run:
        for p in pending:
            print(f"  - [{p['id']}] {p['video_title']}")
        return 0

    cfg = load_config()
    counts = {"done": 0, "not_recipe": 0, "failed": 0}
    for i, p in enumerate(pending, 1):
        print(f"\n({i}/{len(pending)})")
        status = process_one(p, cfg)
        counts[status] += 1
        # Pace below the per-minute token quota: stay well under 250K/min.
        # Low-res video uses ~30K-80K input tokens for a typical recipe video,
        # so 15s between calls keeps us safe even on longer clips.
        if i < len(pending):
            time.sleep(15.0)

    print("\n=== 결과 ===")
    print(f"  성공:     {counts['done']}")
    print(f"  레시피X:  {counts['not_recipe']}")
    print(f"  실패:     {counts['failed']}")
    return 0


def run_single_url(url: str, channel_pk: int | None) -> int:
    """Process a single video URL ad-hoc (handy for testing)."""
    db.init_db()
    load_dotenv()

    if channel_pk is None:
        print("--url 사용 시 --channel <id>도 함께 지정하세요.", file=sys.stderr)
        return 1
    ch = db.get_channel(channel_pk)
    if not ch:
        print(f"id={channel_pk} 채널이 없습니다.", file=sys.stderr)
        return 1

    import re
    m = re.search(r"(?:v=|youtu\.be/|/shorts/)([\w-]{11})", url)
    if not m:
        print(f"YouTube URL에서 video_id를 찾지 못했습니다: {url}", file=sys.stderr)
        return 1
    video_id = m.group(1)

    if not db.video_exists(video_id):
        db.insert_pending_recipe(
            channel_pk=channel_pk,
            video_id=video_id,
            video_url=url,
            video_title=f"(수동 추가) {video_id}",
            thumbnail_url=f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            published_at=None,
        )
    else:
        # reset status so it gets reprocessed
        with db.connect() as con:
            con.execute("UPDATE recipes SET status = 'pending' WHERE video_id = ?", (video_id,))

    pending = [p for p in db.list_pending_recipes() if p["video_id"] == video_id]
    if not pending:
        print("대상 영상을 찾지 못했습니다.", file=sys.stderr)
        return 1

    cfg = load_config()
    status = process_one(pending[0], cfg)
    print(f"\n결과: {status}")
    return 0 if status == "done" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="신규 영상 수집 + Gemini 분석")
    parser.add_argument("--channel", type=int, help="특정 채널 id만 처리")
    parser.add_argument("--url", help="단일 YouTube URL 처리 (--channel 필요)")
    parser.add_argument("--retry", action="store_true", help="실패한 영상 재시도")
    parser.add_argument("--dry-run", action="store_true", help="실제 분석은 하지 않고 대상만 출력")
    parser.add_argument("--limit", type=int, help="처리할 영상 개수 제한 (최신 순)")
    args = parser.parse_args()

    if args.url:
        return run_single_url(args.url, args.channel)
    return run(args.channel, args.retry, args.dry_run, args.limit)


if __name__ == "__main__":
    sys.exit(main())
