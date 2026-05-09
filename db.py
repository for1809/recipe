"""SQLite layer for the recipe app."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

# Allow override via env var so cloud hosts can point at a persistent volume
# (PythonAnywhere: /home/<user>/recipe/data/recipes.db, Fly.io: /data/recipes.db, etc.)
_default = Path(__file__).parent / "data" / "recipes.db"
DB_PATH = Path(os.environ.get("DB_PATH", _default))

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id   TEXT    UNIQUE NOT NULL,        -- YouTube channel UC… or playlist PL…
    name         TEXT    NOT NULL,
    handle       TEXT,
    url          TEXT    NOT NULL,
    kind         TEXT    NOT NULL DEFAULT 'channel',  -- 'channel' | 'playlist'
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS folders (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT    NOT NULL UNIQUE,
    sort_order   INTEGER NOT NULL DEFAULT 0,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS recipes (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_pk         INTEGER NOT NULL,
    video_id           TEXT    UNIQUE NOT NULL,
    video_url          TEXT    NOT NULL,
    video_title        TEXT    NOT NULL,
    thumbnail_url      TEXT,
    published_at       TIMESTAMP,

    title              TEXT,
    servings           TEXT,
    total_time_minutes INTEGER,
    summary            TEXT,
    folder_id          INTEGER REFERENCES folders(id) ON DELETE SET NULL,

    status             TEXT    DEFAULT 'pending',
    error_message      TEXT,

    created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (channel_pk) REFERENCES channels(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ingredients (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_id   INTEGER NOT NULL,
    sort_order  INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    amount      TEXT,
    category    TEXT,
    FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_id   INTEGER NOT NULL,
    sort_order  INTEGER NOT NULL,
    description TEXT    NOT NULL,
    timestamp   TEXT,
    FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tips (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    recipe_id   INTEGER NOT NULL,
    sort_order  INTEGER NOT NULL,
    content     TEXT    NOT NULL,
    FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_recipes_channel    ON recipes(channel_pk);
CREATE INDEX IF NOT EXISTS idx_recipes_status     ON recipes(status);
CREATE INDEX IF NOT EXISTS idx_recipes_published  ON recipes(published_at DESC);
"""


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.executescript(SCHEMA)

        cols = {row[1] for row in con.execute("PRAGMA table_info(channels)")}
        if "kind" not in cols:
            con.execute(
                "ALTER TABLE channels ADD COLUMN kind TEXT NOT NULL DEFAULT 'channel'"
            )

        rcols = {row[1] for row in con.execute("PRAGMA table_info(recipes)")}
        if "folder_id" not in rcols:
            con.execute(
                "ALTER TABLE recipes ADD COLUMN folder_id INTEGER "
                "REFERENCES folders(id) ON DELETE SET NULL"
            )
        con.execute("CREATE INDEX IF NOT EXISTS idx_recipes_folder ON recipes(folder_id)")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def list_channels() -> list[sqlite3.Row]:
    with connect() as con:
        return list(con.execute(
            "SELECT c.*, "
            "  (SELECT COUNT(*) FROM recipes r WHERE r.channel_pk = c.id AND r.status = 'done') AS recipe_count "
            "FROM channels c ORDER BY c.name"
        ))


def get_channel(channel_pk: int) -> sqlite3.Row | None:
    with connect() as con:
        return con.execute("SELECT * FROM channels WHERE id = ?", (channel_pk,)).fetchone()


def get_channel_by_youtube_id(channel_id: str) -> sqlite3.Row | None:
    with connect() as con:
        return con.execute("SELECT * FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()


def insert_channel(
    channel_id: str,
    name: str,
    handle: str | None,
    url: str,
    kind: str = "channel",
) -> int:
    with connect() as con:
        cur = con.execute(
            "INSERT INTO channels (channel_id, name, handle, url, kind) "
            "VALUES (?, ?, ?, ?, ?)",
            (channel_id, name, handle, url, kind),
        )
        return cur.lastrowid


def list_recipes_for_channel(channel_pk: int, status: str | None = "done") -> list[sqlite3.Row]:
    with connect() as con:
        if status:
            return list(con.execute(
                "SELECT * FROM recipes WHERE channel_pk = ? AND status = ? "
                "ORDER BY published_at DESC, id DESC",
                (channel_pk, status),
            ))
        return list(con.execute(
            "SELECT * FROM recipes WHERE channel_pk = ? "
            "ORDER BY published_at DESC, id DESC",
            (channel_pk,),
        ))


def list_recent_recipes(limit: int = 20) -> list[sqlite3.Row]:
    with connect() as con:
        return list(con.execute(
            "SELECT r.*, c.name AS channel_name "
            "FROM recipes r JOIN channels c ON c.id = r.channel_pk "
            "WHERE r.status = 'done' "
            "ORDER BY r.published_at DESC, r.id DESC LIMIT ?",
            (limit,),
        ))


def get_recipe_full(recipe_id: int) -> dict | None:
    with connect() as con:
        recipe = con.execute(
            "SELECT r.*, c.name AS channel_name, c.id AS channel_pk_real "
            "FROM recipes r JOIN channels c ON c.id = r.channel_pk WHERE r.id = ?",
            (recipe_id,),
        ).fetchone()
        if not recipe:
            return None
        ingredients = list(con.execute(
            "SELECT * FROM ingredients WHERE recipe_id = ? ORDER BY sort_order", (recipe_id,)
        ))
        steps = list(con.execute(
            "SELECT * FROM steps WHERE recipe_id = ? ORDER BY sort_order", (recipe_id,)
        ))
        tips = list(con.execute(
            "SELECT * FROM tips WHERE recipe_id = ? ORDER BY sort_order", (recipe_id,)
        ))
        return {
            "recipe": dict(recipe),
            "ingredients": [dict(r) for r in ingredients],
            "steps": [dict(r) for r in steps],
            "tips": [dict(r) for r in tips],
        }


def video_exists(video_id: str) -> bool:
    with connect() as con:
        row = con.execute("SELECT 1 FROM recipes WHERE video_id = ?", (video_id,)).fetchone()
        return row is not None


def insert_pending_recipe(
    channel_pk: int,
    video_id: str,
    video_url: str,
    video_title: str,
    thumbnail_url: str | None,
    published_at: str | None,
) -> int:
    with connect() as con:
        cur = con.execute(
            "INSERT INTO recipes "
            "(channel_pk, video_id, video_url, video_title, thumbnail_url, published_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending')",
            (channel_pk, video_id, video_url, video_title, thumbnail_url, published_at),
        )
        return cur.lastrowid


def save_extracted_recipe(recipe_id: int, data: dict) -> None:
    """Persist Gemini's extraction for an existing pending recipe row."""
    with connect() as con:
        con.execute(
            "UPDATE recipes SET "
            "  title = ?, servings = ?, total_time_minutes = ?, "
            "  summary = ?, status = 'done', error_message = NULL, "
            "  updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (
                data.get("title"),
                data.get("servings"),
                data.get("total_time_minutes"),
                data.get("summary"),
                recipe_id,
            ),
        )
        con.execute("DELETE FROM ingredients WHERE recipe_id = ?", (recipe_id,))
        con.execute("DELETE FROM steps WHERE recipe_id = ?", (recipe_id,))
        con.execute("DELETE FROM tips WHERE recipe_id = ?", (recipe_id,))

        for i, ing in enumerate(data.get("ingredients") or []):
            con.execute(
                "INSERT INTO ingredients (recipe_id, sort_order, name, amount, category) "
                "VALUES (?, ?, ?, ?, ?)",
                (recipe_id, i, ing.get("name", ""), ing.get("amount"), ing.get("category")),
            )
        for i, step in enumerate(data.get("steps") or []):
            con.execute(
                "INSERT INTO steps (recipe_id, sort_order, description, timestamp) "
                "VALUES (?, ?, ?, ?)",
                (recipe_id, i, step.get("description", ""), step.get("timestamp")),
            )
        for i, tip in enumerate(data.get("tips") or []):
            content = tip if isinstance(tip, str) else tip.get("content", "")
            con.execute(
                "INSERT INTO tips (recipe_id, sort_order, content) VALUES (?, ?, ?)",
                (recipe_id, i, content),
            )


def mark_recipe_failed(recipe_id: int, error: str, status: str = "failed") -> None:
    with connect() as con:
        con.execute(
            "UPDATE recipes SET status = ?, error_message = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (status, error[:1000], recipe_id),
        )


def update_recipe_meta(recipe_id: int, fields: dict) -> None:
    """Update top-level recipe fields from the edit form."""
    allowed = {"title", "servings", "total_time_minutes", "summary", "folder_id"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    cols = ", ".join(f"{k} = ?" for k in sets)
    with connect() as con:
        con.execute(
            f"UPDATE recipes SET {cols}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (*sets.values(), recipe_id),
        )


def replace_ingredients(recipe_id: int, items: list[dict]) -> None:
    with connect() as con:
        con.execute("DELETE FROM ingredients WHERE recipe_id = ?", (recipe_id,))
        for i, ing in enumerate(items):
            name = (ing.get("name") or "").strip()
            if not name:
                continue
            con.execute(
                "INSERT INTO ingredients (recipe_id, sort_order, name, amount, category) "
                "VALUES (?, ?, ?, ?, ?)",
                (recipe_id, i, name, ing.get("amount") or None, ing.get("category") or None),
            )


def replace_steps(recipe_id: int, items: list[dict]) -> None:
    with connect() as con:
        con.execute("DELETE FROM steps WHERE recipe_id = ?", (recipe_id,))
        for i, step in enumerate(items):
            desc = (step.get("description") or "").strip()
            if not desc:
                continue
            con.execute(
                "INSERT INTO steps (recipe_id, sort_order, description, timestamp) "
                "VALUES (?, ?, ?, ?)",
                (recipe_id, i, desc, step.get("timestamp") or None),
            )


def replace_tips(recipe_id: int, items: list[str]) -> None:
    with connect() as con:
        con.execute("DELETE FROM tips WHERE recipe_id = ?", (recipe_id,))
        for i, content in enumerate(items):
            content = (content or "").strip()
            if not content:
                continue
            con.execute(
                "INSERT INTO tips (recipe_id, sort_order, content) VALUES (?, ?, ?)",
                (recipe_id, i, content),
            )


def list_pending_recipes(limit: int = 100) -> list[sqlite3.Row]:
    with connect() as con:
        return list(con.execute(
            "SELECT * FROM recipes WHERE status = 'pending' "
            "ORDER BY published_at DESC LIMIT ?",
            (limit,),
        ))


def delete_recipe(recipe_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))


def delete_channel(channel_pk: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM channels WHERE id = ?", (channel_pk,))


# ---- Folders ----------------------------------------------------------------

def list_folders() -> list[sqlite3.Row]:
    with connect() as con:
        return list(con.execute(
            "SELECT f.*, "
            "  (SELECT COUNT(*) FROM recipes r WHERE r.folder_id = f.id AND r.status = 'done') AS recipe_count "
            "FROM folders f ORDER BY f.sort_order, f.name"
        ))


def get_folder(folder_id: int) -> sqlite3.Row | None:
    with connect() as con:
        return con.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()


def create_folder(name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("폴더 이름을 입력해주세요.")
    with connect() as con:
        cur = con.execute(
            "INSERT INTO folders (name, sort_order) VALUES (?, "
            "  COALESCE((SELECT MAX(sort_order) + 1 FROM folders), 0))",
            (name,),
        )
        return cur.lastrowid


def rename_folder(folder_id: int, name: str) -> None:
    name = (name or "").strip()
    if not name:
        raise ValueError("폴더 이름을 입력해주세요.")
    with connect() as con:
        con.execute("UPDATE folders SET name = ? WHERE id = ?", (name, folder_id))


def delete_folder(folder_id: int) -> None:
    """Removes folder; member recipes are unset to NULL via FK ON DELETE SET NULL."""
    with connect() as con:
        con.execute("DELETE FROM folders WHERE id = ?", (folder_id,))


def list_recipes_in_folder(folder_id: int | None) -> list[sqlite3.Row]:
    with connect() as con:
        if folder_id is None:
            return list(con.execute(
                "SELECT r.*, c.name AS channel_name "
                "FROM recipes r JOIN channels c ON c.id = r.channel_pk "
                "WHERE r.status = 'done' AND r.folder_id IS NULL "
                "ORDER BY r.published_at DESC, r.id DESC"
            ))
        return list(con.execute(
            "SELECT r.*, c.name AS channel_name "
            "FROM recipes r JOIN channels c ON c.id = r.channel_pk "
            "WHERE r.status = 'done' AND r.folder_id = ? "
            "ORDER BY r.published_at DESC, r.id DESC",
            (folder_id,),
        ))


def set_recipe_folder(recipe_id: int, folder_id: int | None) -> None:
    with connect() as con:
        con.execute(
            "UPDATE recipes SET folder_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (folder_id, recipe_id),
        )


def count_unfiled() -> int:
    with connect() as con:
        return con.execute(
            "SELECT COUNT(*) FROM recipes WHERE status = 'done' AND folder_id IS NULL"
        ).fetchone()[0]
