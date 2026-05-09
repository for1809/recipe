"""Flask web app: browse + edit recipes."""

from __future__ import annotations

import os

from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)

import db
from youtube_client import (
    fetch_recent_videos,
    looks_like_playlist,
    looks_like_video,
    resolve_channel,
    resolve_video,
)

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-key-change-me")


@app.before_request
def _ensure_db():
    db.init_db()


@app.context_processor
def inject_globals():
    return {"g_channels": db.list_channels(), "g_folders": db.list_folders()}


@app.route("/")
def index():
    channels = db.list_channels()
    folders = db.list_folders()
    recent = db.list_recent_recipes(limit=12)
    unfiled_count = db.count_unfiled()
    return render_template(
        "index.html",
        channels=channels,
        folders=folders,
        recent=recent,
        unfiled_count=unfiled_count,
    )


@app.route("/folders", methods=["GET", "POST"])
def folders_page():
    if request.method == "POST":
        action = request.form.get("action")
        try:
            if action == "create":
                db.create_folder(request.form.get("name", ""))
                flash("폴더를 만들었습니다.")
            elif action == "rename":
                db.rename_folder(int(request.form["folder_id"]), request.form.get("name", ""))
                flash("이름을 바꿨습니다.")
            elif action == "delete":
                db.delete_folder(int(request.form["folder_id"]))
                flash("폴더를 삭제했습니다. (안의 레시피는 미분류로 이동)")
        except Exception as e:
            flash(f"오류: {e}")
        return redirect(url_for("folders_page"))
    return render_template("folders.html", folders=db.list_folders())


@app.route("/folder/<int:folder_id>")
def folder_view(folder_id: int):
    folder = db.get_folder(folder_id)
    if not folder:
        abort(404)
    recipes = db.list_recipes_in_folder(folder_id)
    return render_template("folder.html", folder=folder, recipes=recipes)


@app.route("/folder/none")
def folder_unfiled():
    recipes = db.list_recipes_in_folder(None)
    return render_template(
        "folder.html",
        folder={"id": None, "name": "미분류"},
        recipes=recipes,
        is_unfiled=True,
    )


@app.route("/ingest", methods=["GET"])
def ingest_page():
    pending = db.list_pending_recipes(limit=200)
    failed = _list_failed_recipes()
    return render_template("ingest.html", pending=pending, failed=failed)


@app.route("/ingest/run-one", methods=["POST"])
def ingest_run_one():
    """Process ONE pending recipe and return JSON. Designed to fit any
    request-timeout budget (free hosts often cap at 5 min) and avoid blocking
    the UI for too long.
    """
    from gemini_client import extract_recipe, load_config
    import traceback

    pending = db.list_pending_recipes(limit=1)
    if not pending:
        return {"status": "empty", "message": "대기중 레시피가 없습니다."}

    p = pending[0]
    recipe_id = p["id"]
    title = p["video_title"]

    try:
        cfg = load_config()
        data = extract_recipe(p["video_url"], cfg)
    except Exception as e:
        traceback.print_exc()
        db.mark_recipe_failed(recipe_id, str(e), status="failed")
        return {"status": "error", "id": recipe_id, "title": title, "message": str(e)[:300]}

    if not data.get("is_recipe") or not data.get("ingredients") or not data.get("steps"):
        db.mark_recipe_failed(recipe_id, "레시피 영상이 아니거나 재료/단계가 비어있음", status="not_recipe")
        return {"status": "not_recipe", "id": recipe_id, "title": title}

    db.save_extracted_recipe(recipe_id, data)
    return {"status": "done", "id": recipe_id, "title": title}


@app.route("/ingest/retry-failed", methods=["POST"])
def ingest_retry_failed():
    with db.connect() as con:
        con.execute("UPDATE recipes SET status = 'pending' WHERE status = 'failed'")
    flash("실패한 레시피들을 대기열로 되돌렸습니다.")
    return redirect(url_for("ingest_page"))


def _list_failed_recipes(limit: int = 20):
    with db.connect() as con:
        return list(con.execute(
            "SELECT * FROM recipes WHERE status = 'failed' "
            "ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ))


@app.route("/recipe/<int:recipe_id>/folder", methods=["POST"])
def set_recipe_folder(recipe_id: int):
    """Quick-move a recipe to a folder via AJAX-friendly POST (also works as form)."""
    full = db.get_recipe_full(recipe_id)
    if not full:
        abort(404)
    raw = request.form.get("folder_id", "")
    folder_id = int(raw) if raw else None
    db.set_recipe_folder(recipe_id, folder_id)
    flash("폴더로 이동했습니다." if folder_id else "미분류로 옮겼습니다.")
    return redirect(request.referrer or url_for("recipe", recipe_id=recipe_id))


@app.route("/channel/<int:channel_pk>")
def channel(channel_pk: int):
    ch = db.get_channel(channel_pk)
    if not ch:
        abort(404)
    recipes = db.list_recipes_for_channel(channel_pk, status="done")
    return render_template("channel.html", channel=ch, recipes=recipes)


@app.route("/recipe/<int:recipe_id>")
def recipe(recipe_id: int):
    full = db.get_recipe_full(recipe_id)
    if not full:
        abort(404)
    return render_template("recipe.html", **full)


@app.route("/recipe/<int:recipe_id>/edit", methods=["GET", "POST"])
def edit_recipe(recipe_id: int):
    full = db.get_recipe_full(recipe_id)
    if not full:
        abort(404)

    if request.method == "POST":
        form = request.form

        try:
            ttm = int(form.get("total_time_minutes") or 0) or None
        except ValueError:
            ttm = None

        folder_id_raw = form.get("folder_id")
        try:
            folder_id = int(folder_id_raw) if folder_id_raw else None
        except ValueError:
            folder_id = None

        db.update_recipe_meta(recipe_id, {
            "title": (form.get("title") or "").strip() or None,
            "servings": (form.get("servings") or "").strip() or None,
            "total_time_minutes": ttm,
            "summary": (form.get("summary") or "").strip() or None,
            "folder_id": folder_id,
        })

        # Ingredients arrive as parallel lists: ing_name[], ing_amount[], ing_category[]
        names = form.getlist("ing_name")
        amounts = form.getlist("ing_amount")
        categories = form.getlist("ing_category")
        ingredients = [
            {"name": n, "amount": a, "category": c}
            for n, a, c in zip(names, amounts, categories)
        ]
        db.replace_ingredients(recipe_id, ingredients)

        step_descs = form.getlist("step_description")
        step_ts = form.getlist("step_timestamp")
        steps = [
            {"description": d, "timestamp": t}
            for d, t in zip(step_descs, step_ts)
        ]
        db.replace_steps(recipe_id, steps)

        tip_lines = [t for t in form.getlist("tip") if t.strip()]
        db.replace_tips(recipe_id, tip_lines)

        flash("저장되었습니다.")
        return redirect(url_for("recipe", recipe_id=recipe_id))

    return render_template("edit.html", **full)


@app.route("/add", methods=["GET", "POST"])
def add_source():
    """Single URL field that handles channel / playlist / video.

    Inserts pending recipes into the DB but does *not* run Gemini analysis —
    that happens later via `python ingest.py`.
    """
    if request.method == "GET":
        return render_template("add.html")

    raw = (request.form.get("url") or "").strip()
    if not raw:
        flash("URL을 입력해주세요.")
        return redirect(url_for("add_source"))

    try:
        kind, summary, redirect_pk = _ingest_url(raw)
    except Exception as e:
        flash(f"오류: {e}")
        return redirect(url_for("add_source"))

    flash(summary)
    if redirect_pk is not None:
        return redirect(url_for("channel", channel_pk=redirect_pk))
    return redirect(url_for("add_source"))


def _ingest_url(raw: str) -> tuple[str, str, int | None]:
    """Detect URL type and queue work. Returns (kind, summary_message, channel_pk)."""
    if looks_like_video(raw):
        return _ingest_single_video(raw)
    info = resolve_channel(raw)
    return _ingest_channel_or_playlist(info)


def _ingest_channel_or_playlist(info) -> tuple[str, str, int]:
    existing = db.get_channel_by_youtube_id(info.channel_id)
    if existing:
        channel_pk = existing["id"]
        added = _queue_recent_for_channel(channel_pk, info.channel_id, info.kind)
        kind_ko = "재생목록" if info.kind == "playlist" else "채널"
        return info.kind, f"이미 등록된 {kind_ko}: {existing['name']} — 새 영상 {added}개 대기열에 추가", channel_pk

    channel_pk = db.insert_channel(
        channel_id=info.channel_id,
        name=info.name,
        handle=info.handle,
        url=info.url,
        kind=info.kind,
    )
    added = _queue_recent_for_channel(channel_pk, info.channel_id, info.kind)
    kind_ko = "재생목록" if info.kind == "playlist" else "채널"
    return info.kind, f"{kind_ko} 등록됨: {info.name} — {added}개 영상 대기열에 추가", channel_pk


def _queue_recent_for_channel(channel_pk: int, channel_id: str, kind: str) -> int:
    videos = fetch_recent_videos(channel_id, kind=kind)
    added = 0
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
        added += 1
    return added


def _ingest_single_video(url: str) -> tuple[str, str, int]:
    if (m := _existing_video_pk(url)) is not None:
        return "video", f"이미 등록된 영상입니다 (id={m[0]}).", m[1]

    info = resolve_video(url)
    if not info.channel_id:
        raise RuntimeError("이 영상의 채널 정보를 찾지 못했습니다.")

    ch = db.get_channel_by_youtube_id(info.channel_id)
    if ch:
        channel_pk = ch["id"]
        ch_name = ch["name"]
    else:
        channel_pk = db.insert_channel(
            channel_id=info.channel_id,
            name=info.channel_name,
            handle=info.channel_handle,
            url=info.channel_url,
            kind="channel",
        )
        ch_name = info.channel_name

    if db.video_exists(info.video_id):
        return "video", f"이미 등록된 영상입니다.", channel_pk

    db.insert_pending_recipe(
        channel_pk=channel_pk,
        video_id=info.video_id,
        video_url=info.url,
        video_title=info.title,
        thumbnail_url=info.thumbnail,
        published_at=info.published,
    )
    return "video", f"영상 1개 추가됨: {info.title[:50]} ({ch_name})", channel_pk


def _existing_video_pk(url: str):
    """If the video URL is already in DB, return (recipe_id, channel_pk)."""
    import re
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([\w-]{11})", url)
    if not m:
        return None
    vid = m.group(1)
    with db.connect() as con:
        row = con.execute(
            "SELECT id, channel_pk FROM recipes WHERE video_id = ?", (vid,)
        ).fetchone()
        if row:
            return row["id"], row["channel_pk"]
    return None


@app.route("/recipe/<int:recipe_id>/delete", methods=["POST"])
def delete_recipe(recipe_id: int):
    full = db.get_recipe_full(recipe_id)
    if not full:
        abort(404)
    channel_pk = full["recipe"]["channel_pk"]
    db.delete_recipe(recipe_id)
    flash("레시피가 삭제되었습니다.")
    return redirect(url_for("channel", channel_pk=channel_pk))


@app.template_filter("minutes")
def minutes_filter(value):
    if not value:
        return ""
    try:
        m = int(value)
    except (TypeError, ValueError):
        return str(value)
    if m >= 60:
        h, rem = divmod(m, 60)
        return f"{h}시간 {rem}분" if rem else f"{h}시간"
    return f"{m}분"


@app.template_filter("youtube_embed")
def youtube_embed(url):
    import re
    m = re.search(r"(?:v=|youtu\.be/|/shorts/)([\w-]{11})", url or "")
    if not m:
        return None
    return f"https://www.youtube.com/embed/{m.group(1)}"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
