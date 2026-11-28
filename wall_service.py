"""Cover wall configuration, candidate resolution and arrangement storage.

The service layer keeps the Flask routes thin.  Every state read rebuilds the
wall from *current* database contents: a cover is a candidate only while its
published link still passes the live consent check, and only while at least
one of its editor-authorised booths exists in the current configuration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from database import utcnow
from wall_planner import Candidate, plan_wall

MIN_BOOTHS = 2
MAX_BOOTHS = 6


@dataclass(frozen=True)
class WallCoverInput:
    link_id: int
    booth_mask: int


def mask_for_booths(booths: list[int], booth_count: int) -> int:
    mask = 0
    for booth in booths:
        if 1 <= booth <= booth_count:
            mask |= 1 << (booth - 1)
    return mask


def booths_for_mask(mask: int) -> list[int]:
    return [index + 1 for index in range(MAX_BOOTHS) if mask & (1 << index)]


def parse_booth_count(value: Any) -> int:
    if type(value) is not int or not (MIN_BOOTHS <= value <= MAX_BOOTHS):
        raise ValueError(f"展位数必须是 {MIN_BOOTHS}～{MAX_BOOTHS} 之间的整数")
    return value


def parse_booth_selection(values: Any, booth_count: int) -> list[int]:
    if not isinstance(values, list) or not values:
        raise ValueError("请至少勾选一个展位")
    booths: list[int] = []
    for value in values:
        if type(value) is not int or not (1 <= value <= booth_count):
            raise ValueError("勾选的展位编号无效")
        if value not in booths:
            booths.append(value)
    return sorted(booths)


def _bump_revision(conn, photo_id: int) -> None:
    """Advance the monotonic wall revision.

    Any editor change (booth count, cover authorisation, cover removal) goes
    through here, so an open wall always sees a strictly newer generation and
    reconciles even when the resolved booth->cover map happens to be
    identical (e.g. shrinking the booth count).
    """
    conn.execute(
        """
        UPDATE wall_configs SET wall_revision = wall_revision + 1, updated_at = ?
        WHERE photo_id = ?
        """,
        (utcnow(), photo_id),
    )


def save_config(conn, photo_id: int, booth_count: int) -> dict:
    parse_booth_count(booth_count)
    row = conn.execute(
        "SELECT * FROM wall_configs WHERE photo_id = ?", (photo_id,)
    ).fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO wall_configs
                (photo_id, booth_count, wall_revision, updated_at)
            VALUES (?, ?, 1, ?)
            """,
            (photo_id, booth_count, utcnow()),
        )
    elif row["booth_count"] != booth_count:
        conn.execute(
            """
            UPDATE wall_configs
            SET booth_count = ?, wall_revision = wall_revision + 1, updated_at = ?
            WHERE photo_id = ?
            """,
            (booth_count, utcnow(), photo_id),
        )
    # Booth bits above the new count can never be served, but keep stored
    # masks intact so shrinking then growing again restores the editor's
    # earlier choices.
    return get_config(conn, photo_id)


def get_config(conn, photo_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM wall_configs WHERE photo_id = ?", (photo_id,)
    ).fetchone()
    if row is None:
        return None
    return {
        "booth_count": row["booth_count"],
        "wall_revision": row["wall_revision"],
        "updated_at": row["updated_at"],
    }


def list_wall_covers(conn, photo_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT wc.*, l.link_key, l.selected_box_id,
               b.name AS subject_name
        FROM wall_covers wc
        JOIN links l ON l.id = wc.link_id
        LEFT JOIN boxes b ON b.id = l.selected_box_id
        WHERE wc.photo_id = ?
        ORDER BY wc.id
        """,
        (photo_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def upsert_wall_cover(
    conn, photo_id: int, link_id: int, booths: list[int]
) -> None:
    config = get_config(conn, photo_id)
    if config is None:
        raise ValueError("请先设置展位数量")
    booth_count = config["booth_count"]
    selected = parse_booth_selection(booths, booth_count)
    link = conn.execute(
        "SELECT * FROM links WHERE id = ? AND photo_id = ?",
        (link_id, photo_id),
    ).fetchone()
    if link is None:
        raise ValueError("该合照不存在这个已发布封面")
    mask = mask_for_booths(selected, booth_count)
    now = utcnow()
    conn.execute(
        """
        INSERT INTO wall_covers (photo_id, link_id, booth_mask, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (photo_id, link_id) DO UPDATE SET
            booth_mask = excluded.booth_mask,
            updated_at = excluded.updated_at
        """,
        (photo_id, link_id, mask, now, now),
    )
    _bump_revision(conn, photo_id)


def remove_wall_cover(conn, photo_id: int, link_id: int) -> None:
    cursor = conn.execute(
        "DELETE FROM wall_covers WHERE photo_id = ? AND link_id = ?",
        (photo_id, link_id),
    )
    if cursor.rowcount:
        _bump_revision(conn, photo_id)


def _load_arrangement(conn, photo_id: int) -> tuple[int, int, dict[int, int]]:
    row = conn.execute(
        "SELECT * FROM wall_arrangements WHERE photo_id = ?", (photo_id,)
    ).fetchone()
    if row is None:
        return 0, 0, {}
    try:
        keys = row.keys()
        raw = json.loads(row["assignments"])
        previous = {int(k): int(v) for k, v in raw.items()}
    except (ValueError, TypeError):
        previous = {}
    seen = row["seen_revision"] if "seen_revision" in keys else 0
    return row["generation"], seen, previous


def _save_arrangement(
    conn, photo_id: int, generation: int, seen_revision: int, plan: dict
) -> None:
    conn.execute(
        """
        INSERT INTO wall_arrangements
            (photo_id, generation, seen_revision, assignments, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (photo_id) DO UPDATE SET
            generation = excluded.generation,
            seen_revision = excluded.seen_revision,
            assignments = excluded.assignments,
            updated_at = excluded.updated_at
        """,
        (
            photo_id,
            generation,
            seen_revision,
            json.dumps(plan, sort_keys=True),
            utcnow(),
        ),
    )


def resolve_wall(
    conn,
    photo_id: int,
    link_validator: Callable[[Any], tuple[bool, str]],
    image_url_builder: Callable[[str], str],
) -> dict:
    """Build the current wall state and persist the resolved arrangement.

    ``link_validator`` receives a links row and returns ``(valid, reason)``
    so this module stays independent of the crop/consent rules in app.py.
    """
    config = get_config(conn, photo_id)
    stored_generation, seen_revision, previous = _load_arrangement(conn, photo_id)
    if config is None:
        return {
            "configured": False,
            "generation": stored_generation,
            "booth_count": 0,
            "booths": [],
            "candidate_count": 0,
        }

    booth_count = config["booth_count"]
    booth_indices = list(range(1, booth_count + 1))
    stored = list_wall_covers(conn, photo_id)

    candidates: list[Candidate] = []
    candidate_meta: dict[int, dict] = {}
    for row in stored:
        link = conn.execute(
            "SELECT * FROM links WHERE id = ?", (row["link_id"],)
        ).fetchone()
        if link is None:
            # Defensive: wall_covers normally cascades away with the link.
            candidate_meta[row["link_id"]] = {
                "valid": False,
                "reason": "封面已被删除",
                "subject_id": None,
                "subject_name": row["subject_name"] or "",
                "booths": [b for b in booths_for_mask(row["booth_mask"]) if b <= booth_count],
                "image_url": image_url_builder(row["link_key"]),
                "link_key": row["link_key"],
            }
            continue
        valid, reason = link_validator(link)
        allowed = [b for b in booths_for_mask(row["booth_mask"]) if b <= booth_count]
        if not valid or not allowed:
            candidate_meta[row["link_id"]] = {
                "valid": False,
                "reason": reason if not valid else "没有勾选任何当前展位",
                "subject_id": link["selected_box_id"],
                "subject_name": row["subject_name"] or "",
                "booths": allowed,
                "image_url": image_url_builder(link["link_key"]),
                "link_key": link["link_key"],
            }
            continue
        subject_id = link["selected_box_id"] or 0
        candidates.append(
            Candidate(
                cover_id=link["id"],
                subject_id=subject_id,
                booths=frozenset(allowed),
            )
        )
        candidate_meta[link["id"]] = {
            "valid": True,
            "reason": "",
            "subject_id": subject_id,
            "subject_name": row["subject_name"] or "",
            "booths": allowed,
            "image_url": image_url_builder(link["link_key"]),
            "link_key": link["link_key"],
        }

    plan = plan_wall(booth_indices, candidates, previous=previous)

    # The generation is a strictly monotonic clock shared with the wall page.
    # It advances when either the editor-side configuration/candidate set
    # changed (a wall_revision bump not yet observed) or the resolved
    # arrangement moved (live consent changes touch no editor table).  With
    # no change at all the generation is preserved, so an unchanged wall
    # keeps exactly the same arrangement and does not re-render.
    revision = config["wall_revision"]
    editor_changed = revision > seen_revision
    arrangement_moved = plan.assignments != previous
    if stored_generation == 0 or editor_changed or arrangement_moved:
        generation = max(stored_generation, revision) + (
            1 if stored_generation else 0
        )
    else:
        generation = stored_generation
    if generation != stored_generation or editor_changed:
        _save_arrangement(conn, photo_id, generation, revision, plan.assignments)

    booths_payload = []
    for booth in booth_indices:
        cover_id = plan.cover_on(booth)
        entry: dict[str, int | str | None] = {
            "booth": booth,
            "cover_id": None,
            "image_url": None,
            "subject_id": None,
            "subject_name": "",
            "link_key": None,
            "status": "empty",
        }
        if cover_id is not None:
            meta = candidate_meta[cover_id]
            entry.update(
                {
                    "cover_id": cover_id,
                    "image_url": meta["image_url"],
                    "subject_id": meta["subject_id"],
                    "subject_name": meta["subject_name"],
                    "link_key": meta["link_key"],
                    "status": "assigned",
                }
            )
        booths_payload.append(entry)

    return {
        "configured": True,
        "generation": generation,
        "booth_count": booth_count,
        "wall_revision": revision,
        "booths": booths_payload,
        "candidate_count": len(candidates),
        "stored_covers": [
            {
                "link_id": row["link_id"],
                "link_key": row["link_key"],
                "subject_name": row["subject_name"] or "",
                "booths": [
                    b
                    for b in booths_for_mask(row["booth_mask"])
                    if b <= booth_count
                ],
                "valid": candidate_meta.get(row["link_id"], {}).get("valid", False),
                "reason": candidate_meta.get(row["link_id"], {}).get("reason", ""),
                "image_url": candidate_meta.get(row["link_id"], {}).get(
                    "image_url", image_url_builder(row["link_key"])
                ),
            }
            for row in stored
        ],
    }
