"""End-to-end tests for the cover wall: config, candidates, re-planning,
live consent withdrawal and the monotonic generation contract."""

from __future__ import annotations

import io
import os
import importlib
import sqlite3

import pytest
from PIL import Image


def make_png(width=1200, height=1000, colour=(180, 190, 200)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture()
def app(tmp_path):
    os.environ["DATA_DIR"] = str(tmp_path)
    import app as app_module

    importlib.reload(app_module)
    application = app_module.create_app(
        {
            "TESTING": True,
            "DATA_DIR": tmp_path,
            "DATABASE_PATH": tmp_path / "test.db",
            "PHOTO_DIR": tmp_path / "photos",
            "CROP_DIR": tmp_path / "crops",
            "SECRET_KEY": "wall-secret",
        }
    )
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


def upload(client):
    response = client.post(
        "/upload",
        data={"photo": (io.BytesIO(make_png()), "group.png")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    return response.headers["Location"].rsplit("/", 1)[-1]


def save_people(client, manage_key):
    # Narrow, well-separated frames so each subject's maximal 4:5 crop stays
    # clear of the other people's pixels (a later revocation must not block
    # the other covers).
    saved = client.post(
        f"/api/photo/{manage_key}/boxes",
        json={
            "boxes": [
                {"name": "阿青", "consented": True, "x0": 10, "y0": 100, "x1": 50, "y1": 800},
                {"name": "小岚", "consented": True, "x0": 1000, "y0": 100, "x1": 1040, "y1": 800},
                {"name": "阿蓝", "consented": True, "x0": 500, "y0": 100, "x1": 540, "y1": 800},
            ]
        },
    ).get_json()
    return {box["name"]: box["id"] for box in saved["boxes"]}


def publish_cover(client, manage_key, box_id):
    response = client.post(
        f"/photo/{manage_key}/preview",
        data={"selected_box_id": str(box_id)},
    )
    preview_key = response.headers["Location"].rsplit("/", 1)[-1]
    client.post(f"/preview/{preview_key}/publish")
    with sqlite3.connect(client.application.config["DATABASE_PATH"]) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM links WHERE selected_box_id = ? ORDER BY id DESC LIMIT 1",
            (box_id,),
        ).fetchone()
    return dict(row)


def wall_state(client, manage_key):
    return client.get(f"/api/photo/{manage_key}/wall/state").get_json()["wall"]


def test_wall_requires_configuration_and_404s_display(client):
    manage_key = upload(client)
    assert client.get(f"/wall/{manage_key}").status_code == 404
    state = wall_state(client, manage_key)
    assert state["configured"] is False


def test_booth_count_validation_bounds(client):
    manage_key = upload(client)
    for bad in (1, 7, 0, "3", None, True):
        response = client.post(
            f"/api/photo/{manage_key}/wall/config", json={"booth_count": bad}
        )
        assert response.status_code == 400, bad
    ok = client.post(
        f"/api/photo/{manage_key}/wall/config", json={"booth_count": 4}
    )
    assert ok.status_code == 200
    assert ok.get_json()["config"]["booth_count"] == 4


def test_full_wall_arrangement_maximum_and_unique_subject(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    lan = publish_cover(client, manage_key, people["小岚"])
    lan_second = publish_cover(client, manage_key, people["小岚"])

    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 3})
    # 阿青 can only use booth 1; both 小岚 covers share one subject.
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": lan["id"], "booths": [1, 2]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": lan_second["id"], "booths": [2, 3]},
    )

    state = wall_state(client, manage_key)
    filled = {b["booth"]: b["cover_id"] for b in state["booths"] if b["cover_id"]}
    assert len(filled) == 2                      # maximum possible (two subjects)
    assert filled[1] == qing["id"]
    shown_subjects = [b["subject_id"] for b in state["booths"] if b["cover_id"]]
    assert len(set(shown_subjects)) == len(shown_subjects) == 2


def test_unchanged_conditions_keep_the_same_arrangement_and_generation(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    lan = publish_cover(client, manage_key, people["小岚"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 3})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1, 2]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": lan["id"], "booths": [2, 3]},
    )
    first = wall_state(client, manage_key)
    second = wall_state(client, manage_key)
    assert first["generation"] == second["generation"]
    assert [b["cover_id"] for b in first["booths"]] == [
        b["cover_id"] for b in second["booths"]
    ]


def test_withdrawn_consent_pulls_cover_and_generation_advances(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    lan = publish_cover(client, manage_key, people["小岚"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 2})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": lan["id"], "booths": [2]},
    )
    before = wall_state(client, manage_key)
    assert before["booths"][0]["status"] == "assigned"

    client.post(f"/photo/{manage_key}/boxes/{people['阿青']}/revoke")
    after = wall_state(client, manage_key)
    assert after["generation"] > before["generation"]
    assert after["booths"][0]["cover_id"] is None
    assert after["booths"][0]["status"] == "empty"
    # The stopped cover is still listed for the editor with a reason.
    stored = {row["link_id"]: row for row in after["stored_covers"]}
    assert stored[qing["id"]]["valid"] is False
    assert stored[qing["id"]]["reason"]
    # The untouched booth keeps its image: the seeded arrangement is sticky,
    # so 小岚 stays on booth 2 rather than reshuffling.
    assert after["booths"][1]["cover_id"] == lan["id"]
    assert after["booths"][0]["cover_id"] is None


def test_cover_removed_from_booth_candidates_is_taken_down(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 2})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1, 2]},
    )
    before = wall_state(client, manage_key)
    assert before["booths"][0]["cover_id"] == qing["id"]

    # Editor narrows the authorisation to booth 2 only.
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [2]},
    )
    after = wall_state(client, manage_key)
    assert after["booths"][0]["cover_id"] is None
    assert after["booths"][1]["cover_id"] == qing["id"]


def test_arrangement_survives_restart_and_generation_is_monotonic(client, app, tmp_path):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    lan = publish_cover(client, manage_key, people["小岚"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 3})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1, 2]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": lan["id"], "booths": [2, 3]},
    )
    before = wall_state(client, manage_key)
    gen_before = before["generation"]

    import app as app_module

    restarted = app_module.create_app(
        {
            "TESTING": True,
            "DATA_DIR": tmp_path,
            "DATABASE_PATH": tmp_path / "test.db",
            "PHOTO_DIR": tmp_path / "photos",
            "CROP_DIR": tmp_path / "crops",
            "SECRET_KEY": "wall-secret",
        }
    )
    state = restarted.test_client().get(
        f"/api/photo/{manage_key}/wall/state"
    ).get_json()["wall"]
    assert [b["cover_id"] for b in state["booths"]] == [
        b["cover_id"] for b in before["booths"]
    ]
    assert state["generation"] == gen_before  # unchanged conditions, same gen


def test_display_page_embeds_state_and_state_is_no_store(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 2})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1]},
    )
    page = client.get(f"/wall/{manage_key}")
    assert page.status_code == 200
    assert b"window.WALL_DISPLAY" in page.data
    state_resp = client.get(f"/api/photo/{manage_key}/wall/state")
    assert "no-store" in state_resp.headers["Cache-Control"]


def test_booth_count_change_advances_generation_even_if_assignments_match(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    lan = publish_cover(client, manage_key, people["小岚"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 3})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": lan["id"], "booths": [2]},
    )
    before = wall_state(client, manage_key)
    # Shrinking to two booths leaves booth->cover identical, yet the open
    # wall must rebuild its slots, so the generation must still advance.
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 2})
    after = wall_state(client, manage_key)
    assert after["generation"] > before["generation"]
    assert after["booth_count"] == 2


def test_cover_save_requires_known_link_and_booth(client):
    manage_key = upload(client)
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 2})
    bad_link = client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": 9999, "booths": [1]},
    )
    assert bad_link.status_code == 400
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    no_booth = client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": []},
    )
    assert no_booth.status_code == 400
    out_of_range = client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [3]},
    )
    assert out_of_range.status_code == 400


def test_same_subject_second_cover_cannot_duplicate_them(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    first = publish_cover(client, manage_key, people["阿青"])
    second = publish_cover(client, manage_key, people["阿青"])
    other = publish_cover(client, manage_key, people["小岚"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 3})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": first["id"], "booths": [1, 2]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": second["id"], "booths": [2, 3]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": other["id"], "booths": [1, 2, 3]},
    )
    state = wall_state(client, manage_key)
    shown = [b for b in state["booths"] if b["cover_id"]]
    subjects = [b["subject_id"] for b in shown]
    assert len(subjects) == len(set(subjects)) == 2
    # The smallest cover id deterministically represents the shared subject.
    qing_booth = next(b for b in shown if b["subject_id"] == people["阿青"])
    assert qing_booth["cover_id"] == first["id"]


def test_removing_cover_replans_and_removes_candidate(client):
    manage_key = upload(client)
    people = save_people(client, manage_key)
    qing = publish_cover(client, manage_key, people["阿青"])
    lan = publish_cover(client, manage_key, people["小岚"])
    client.post(f"/api/photo/{manage_key}/wall/config", json={"booth_count": 2})
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": qing["id"], "booths": [1]},
    )
    client.post(
        f"/api/photo/{manage_key}/wall/covers",
        json={"link_id": lan["id"], "booths": [2]},
    )
    response = client.post(
        f"/api/photo/{manage_key}/wall/covers/{qing['id']}/remove", json={}
    )
    assert response.status_code == 200
    state = response.get_json()["wall"]
    assert state["booths"][0]["cover_id"] is None
    assert all(row["link_id"] != qing["id"] for row in state["stored_covers"])
