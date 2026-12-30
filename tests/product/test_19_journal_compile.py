"""V3-3：成书编译核对容量、省略理由、必写和快照。"""
import os
import uuid

from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.journal.book import compile_book, local_plan
from app.main import create_app
from app.services.accounts import provision_user


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _headers(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _moments():
    return [
        {"id": "m1", "quote": "苏州河很美。", "place": "苏州河", "day": "", "status": "opinion", "pinned": False},
        {"id": "m2", "quote": "桥边坐了一会儿。", "place": "", "day": "", "status": "experienced", "pinned": True},
    ]


def test_compile_requires_omitted_reason_and_keeps_pinned():
    moments = _moments()
    plan = {
        "book_title": "苏州河",
        "pages": [
            {
                "title": "苏州河",
                "layout": "solo",
                "pack": "tide",
                "header": "script",
                "sections": [{"refs": ["m1"], "heading": "", "body": "很美。写下这两个字，又觉得写轻了。", "style": "letter"}],
            }
        ],
        "omitted": [],
    }
    try:
        compile_book(plan, moments, "苏州河", strict=True)
        raise AssertionError("pinned leftover should fail")
    except ValueError as exc:
        assert "未处理" in str(exc) or "必写" in str(exc)
    plan["omitted"] = [{"ref": "m2", "reason": "minor"}]
    try:
        compile_book(plan, moments, "苏州河", strict=True)
        raise AssertionError("pinned omit should fail")
    except ValueError:
        pass
    plan["pages"][0]["layout"] = "walk"
    plan["pages"][0]["sections"].append({"refs": ["m2"], "heading": "桥边", "body": "坐了一会儿。", "style": "pencil"})
    plan["omitted"] = []
    book = compile_book(plan, moments, "苏州河", strict=True)
    assert book["page_count"] == 1
    assert book["pages"][0]["refs"] == ["m1", "m2"]
    assert book["omitted"] == []
    compose = book["pages"][0]["compose"]
    assert compose["plan"] == "walk"
    assert compose["header"] == "script"
    assert compose["sections"][0]["style"] == "letter"
    assert compose["sections"][0]["frame"] in {"collage", "portrait", "polaroid", "postcard", "magazine"}
    assert compose["sections"][0]["hints"]


def test_compile_rejects_duplicate_refs_and_capacity_mismatch():
    moments = _moments()
    dup = {
        "book_title": "苏州河",
        "pages": [
            {
                "title": "苏州河",
                "layout": "walk",
                "pack": "tide",
                "header": "script",
                "sections": [
                    {"refs": ["m1"], "heading": "河", "body": "很美。", "style": "pencil"},
                    {"refs": ["m1"], "heading": "又", "body": "很美。", "style": "pencil"},
                ],
            }
        ],
        "omitted": [{"ref": "m2", "reason": "minor"}],
    }
    try:
        compile_book(dup, moments, "苏州河", strict=True)
        raise AssertionError("duplicate refs should fail")
    except ValueError:
        pass
    bad_layout = {
        "book_title": "苏州河",
        "pages": [
            {
                "title": "苏州河",
                "layout": "solo",
                "pack": "tide",
                "header": "script",
                "sections": [
                    {"refs": ["m1"], "heading": "", "body": "很美。", "style": "pencil"},
                    {"refs": ["m2"], "heading": "桥", "body": "坐了一会儿。", "style": "pencil"},
                ],
            }
        ],
        "omitted": [],
    }
    try:
        compile_book(bad_layout, moments, "苏州河", strict=True)
        raise AssertionError("solo cannot hold two sections")
    except ValueError as exc:
        assert "段数" in str(exc)


def test_local_plan_covers_all_or_omits_minor():
    moments = [{"id": f"m{i}", "quote": f"第{i}件事。", "place": "", "day": "", "pinned": False} for i in range(1, 4)]
    plan = local_plan(moments, "这一趟")
    book = compile_book(plan, moments, "这一趟", strict=True)
    used = {ref for page in book["pages"] for ref in page["refs"]}
    omitted = {item["ref"] for item in book["omitted"]}
    assert used | omitted == {"m1", "m2", "m3"}


def test_generate_book_includes_omitted_and_refs():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        username = f"cmp-{uuid.uuid4().hex[:8]}"
        provision_user(app.state.runtime.engine, username, "jia-pass")
        client = TestClient(app)
        session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
        csrf = session.json()["csrf_token"]
        trip_id = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "苏州河一日"}).json()["trip_id"]
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "苏州河很美。给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        book = made.json()["book"]
        assert book["pages"][0]["refs"] == ["m1"]
        assert "omitted" in book
        assert book["pages"][0]["layout"] == "solo"
        assert book["pages"][0]["compose"]["plan"] == "solo"
        assert book["pages"][0]["compose"]["sections"][0]["motif"]
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_stale_snapshot_rebuilds_after_memory_change():
    import asyncio

    from app.journal import book as bookmod

    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        username = f"cmp-{uuid.uuid4().hex[:8]}"
        owner_id = provision_user(app.state.runtime.engine, username, "jia-pass")
        client = TestClient(app)
        session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
        csrf = session.json()["csrf_token"]
        trip_id = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "苏州河一日"}).json()["trip_id"]
        client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "苏州河很美。"})
        original = bookmod._plan_pages
        calls = {"n": 0}

        async def wrapped(runtime, owner, moments, title, errors=None, previous=None):
            calls["n"] += 1
            if calls["n"] == 1:
                client.post(
                    f"/api/v1/trips/{trip_id}/journal/moments",
                    headers=_headers(csrf),
                    json={"text": "桥边坐了一会儿。"},
                )
            return await original(runtime, owner, moments, title, errors=errors, previous=previous)

        bookmod._plan_pages = wrapped
        try:
            made = client.post(
                f"/api/v1/trips/{trip_id}/journal/book",
                headers=_headers(csrf),
                json={"text": "给这趟旅行做本手账", "may_generate": True},
            )
        finally:
            bookmod._plan_pages = original
        assert made.status_code == 200, made.text
        quotes = " ".join(
            section["originalText"]
            for page in made.json()["book"]["pages"]
            for section in page["compose"]["sections"]
        )
        assert "苏州河" in quotes
        assert "桥边" in quotes
        assert calls["n"] >= 2
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
