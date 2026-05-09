"""CLI: register a YouTube channel or playlist to track.

Usage:
    python add_channel.py "https://www.youtube.com/@anam_sunsaeng"
    python add_channel.py "@anam_sunsaeng"
    python add_channel.py "UCxxxxxxxxxxxxxxxxxxxxxx"
    python add_channel.py "https://www.youtube.com/playlist?list=PLxxxxxx"
    python add_channel.py "PLxxxxxxxxxxxxx"
    python add_channel.py --list
    python add_channel.py --remove <channel_pk>
"""

from __future__ import annotations

import argparse
import sys

import db
from youtube_client import resolve_channel


def cmd_add(input_str: str) -> int:
    db.init_db()
    try:
        info = resolve_channel(input_str)
    except Exception as e:
        print(f"[ERROR] 채널 정보를 찾을 수 없습니다: {e}", file=sys.stderr)
        return 1

    existing = db.get_channel_by_youtube_id(info.channel_id)
    if existing:
        print(f"이미 등록된 채널: {existing['name']} (id={existing['id']})")
        return 0

    pk = db.insert_channel(
        channel_id=info.channel_id,
        name=info.name,
        handle=info.handle,
        url=info.url,
        kind=info.kind,
    )
    label = "재생목록" if info.kind == "playlist" else "채널"
    print(f"{label} 등록 완료: {info.name} ({info.handle or info.channel_id}) [id={pk}]")
    return 0


def cmd_list() -> int:
    db.init_db()
    rows = db.list_channels()
    if not rows:
        print("등록된 채널이 없습니다.")
        return 0
    print(f"{'id':>4}  {'종류':<6}  {'이름':<28}  {'핸들/ID':<24}  레시피수")
    print("-" * 80)
    for r in rows:
        kind_label = "재생목록" if r["kind"] == "playlist" else "채널"
        identifier = r["handle"] or r["channel_id"]
        print(f"{r['id']:>4}  {kind_label:<6}  {r['name'][:28]:<28}  {identifier[:24]:<24}  {r['recipe_count']}")
    return 0


def cmd_remove(pk: int) -> int:
    db.init_db()
    ch = db.get_channel(pk)
    if not ch:
        print(f"id={pk} 채널이 없습니다.", file=sys.stderr)
        return 1
    db.delete_channel(pk)
    print(f"삭제됨: {ch['name']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="YouTube 채널 등록/삭제")
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--list", action="store_true", help="등록된 채널 목록")
    g.add_argument("--remove", type=int, metavar="ID", help="채널 삭제 (id 지정)")
    parser.add_argument("input", nargs="?", help="채널 URL / @handle / UC ID")
    args = parser.parse_args()

    if args.list:
        return cmd_list()
    if args.remove is not None:
        return cmd_remove(args.remove)
    if not args.input:
        parser.print_help()
        return 1
    return cmd_add(args.input)


if __name__ == "__main__":
    sys.exit(main())
