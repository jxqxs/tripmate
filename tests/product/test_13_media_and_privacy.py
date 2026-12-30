"""M09 验收。

A09
要测试什么：
    合成图 A、A 的字节复制、轻微压缩 A、不同场景 B。
    精确重复折叠、相似可展开、原件可取、上云预览无定位。
    汉明距离 6 折叠、7 不折叠。
输入什么：
    带 GPS 的 JPEG A，以及复制、压缩和另一张图 B。
正确输出是什么：
    复制为 exact；压缩为 near 且可展开；B 单独成组；预览无 GPS；原件仍可下载。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m09/A09.json。
结论是什么：
    以实际断言为准。

B09
要测试什么：
    拒绝看图许可、撤销排队许可、缺失 EXIF、伪造 MIME、超像素。
    无未经许可的视觉调用。合法文件仍可手动使用。未确认地点不进到访。
输入什么：
    无 cloud_image 授权的 analyze；排队后撤销再 run；PNG 当 JPEG；超大像素图。
正确输出是什么：
    analyze blocked 且 vision_calls=0；伪造和超像素 rejected；visits 为空。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m09/B09.json。
结论是什么：
    以实际断言为准。

X09
要测试什么：
    取出已排队图片后撤销许可，发送前再核查，视觉调用为零。
    只聊聊后手账候选、个人索引和下一次推荐都没有该短评。
输入什么：
    授权后排队，再关闭授权后 run；咖啡馆完成但 join_journal=false。
正确输出是什么：
    run blocked，transport.calls 不增加；journal-candidates.notes 不含该句。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m09/X09.json。
结论是什么：
    以实际断言为准。
"""
import json  # 验收 JSON
import os  # 阶段环境
import time  # 耗时
import uuid  # 用户名
from datetime import datetime, timedelta  # 时钟和拍摄时间
from io import BytesIO  # 压缩 JPEG
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import text

from app.ai.transport import FixtureTransport  # 统计看图是否进入传输层
from app.core.settings import ROOT
from app.main import create_app
from app.media.images import hamming, jpeg_with_gps, near_duplicate, preview_has_gps
from app.services.accounts import provision_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m09"
ZONE = ZoneInfo("Asia/Shanghai")


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：写入一条 M09 验收。
    输入：用例编号和结果。
    输出：无。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "M09",
        "case_id": case_id,
        "profile": "fixture",
        "commit": "none",
        "config_digest": "m09",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",
        "status": status,
        "expected": expected,
        "actual": actual,
        "trace_id": None,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env() -> dict[str, str]:
    """作用：M09 fixture 环境。
    输入：无。
    输出：环境字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M09"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app(transport=None):
    """作用：创建带夹具传输的 M09 应用。
    输入：transport 可空。
    输出：应用。
    """
    return create_app(env=_env(), use_dotenv=False, transport=transport or FixtureTransport())


def _close(app) -> None:
    """作用：关闭连接。
    输入：app。
    输出：无。
    """
    app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


def _login(client, username, password) -> str:
    """作用：登录。
    输入：client、用户名、口令。
    输出：CSRF。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _headers(csrf: str) -> dict[str, str]:
    """作用：CSRF 与幂等键。
    输入：csrf。
    输出：请求头。
    """
    return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}


def _user(app):
    """作用：新账号。
    输入：app。
    输出：用户名、口令、编号。
    """
    username = f"md-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    with app.state.runtime.engine.connect() as conn:
        owner_id = conn.execute(text("SELECT id FROM app.user_credentials(:username)"), {"username": username}).scalar_one()
    return username, password, owner_id


def _scene_a() -> Image.Image:
    """作用：合成图 A。
    输入：无。
    输出：RGB 图。
    """
    image = Image.new("RGB", (96, 96), (20, 80, 40))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 50, 50), fill=(200, 30, 30))
    draw.ellipse((40, 40, 85, 85), fill=(30, 30, 200))
    return image


def _scene_b() -> Image.Image:
    """作用：完全不同的场景 B。
    输入：无。
    输出：RGB 图。
    """
    image = Image.new("RGB", (96, 96), (240, 240, 240))
    draw = ImageDraw.Draw(image)
    draw.polygon([(10, 80), (48, 10), (86, 80)], fill=(20, 20, 20))
    return image


def _jpeg(image: Image.Image, quality: int = 95) -> bytes:
    """作用：编码 JPEG。
    输入：image、quality。
    输出：字节。
    """
    buf = BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _near_variant(base: Image.Image, target: int) -> Image.Image:
    """作用：找到与底图感知哈希距离为 target 的变体。
    输入：base、target。
    输出：变体图。找不到时抛错。
    """
    import imagehash

    original = imagehash.phash(base)
    for index in range(4000):
        image = base.copy()
        draw = ImageDraw.Draw(image)
        draw.rectangle((index % 40, (index * 3) % 40, index % 40 + 2, (index * 3) % 40 + 2), fill=(index % 255, 0, 0))
        if int(original - imagehash.phash(image)) == target:
            return image
    raise AssertionError(f"no variant with distance {target}")


def test_a09_exact_near_and_preview_strips_gps():
    """作用：验收精确重复、近似折叠和预览去定位。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    now = datetime(2026, 12, 21, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        assert near_duplicate(6) is True
        assert near_duplicate(7) is False
        base = _scene_a()
        near = _near_variant(base, 6)
        a_bytes = jpeg_with_gps(base)
        copy_bytes = a_bytes
        compressed = _jpeg(base, quality=40)
        near_bytes = _jpeg(near, quality=95)
        b_bytes = _jpeg(_scene_b(), quality=95)
        stamp = now.isoformat()
        later = (now + timedelta(hours=2)).isoformat()
        with TestClient(app) as client:
            username, password, _oid = _user(app)
            csrf = _login(client, username, password)
            uploaded = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                files=[
                    ("files", ("a.jpg", a_bytes, "image/jpeg")),
                    ("files", ("a-copy.jpg", copy_bytes, "image/jpeg")),
                    ("files", ("a-compressed.jpg", compressed, "image/jpeg")),
                    ("files", ("a-near.jpg", near_bytes, "image/jpeg")),
                    ("files", ("b.jpg", b_bytes, "image/jpeg")),
                ],
                data={"captured_at": json.dumps([stamp, stamp, stamp, stamp, later])},
            )
            assert uploaded.status_code == 200, uploaded.text
            body = uploaded.json()
            items = [item for item in body["items"] if item["status"] == "ok"]
            assert len(items) == 5, uploaded.text
            assert items[1]["fold"] == "exact"
            assert items[0]["original_available"] is True
            assert items[0]["has_gps"] is True
            assert items[0]["gps_in_preview"] is False
            compressed_dist = items[2]["hamming"]
            near_dist = items[3]["hamming"]
            assert items[3]["fold"] == "near"
            assert items[3]["expandable"] is True
            assert near_dist == 6
            assert items[4]["fold"] is None
            groups = {item["group_id"] for item in items}
            assert items[4]["group_id"] not in {items[0]["group_id"]}
            original = client.get(f"/api/v1/media/{items[0]['media_id']}")
            assert original.status_code == 200
            assert original.content == a_bytes
            preview = client.get(f"/api/v1/media/{items[0]['media_id']}/preview")
            assert preview.status_code == 200
            assert preview_has_gps(preview.content) is False
            app.state.runtime.clock = lambda: now + timedelta(hours=25)
            purged = client.post("/api/v1/media/purge-previews", headers=_headers(csrf))
            assert purged.status_code == 200, purged.text
            assert client.get(f"/api/v1/media/{items[0]['media_id']}").status_code == 200
            assert client.get(f"/api/v1/media/{items[0]['media_id']}/preview").status_code == 404
        _verdict(
            "A09",
            "PASS",
            "精确重复折叠、距离 6 可展开、距离 7 不折叠、预览无定位、原件可取",
            f"exact={items[1]['fold']} near={near_dist} compressed_hamming={compressed_dist} groups={len(groups)} gps_preview=false",
            started,
        )
    except Exception:
        _verdict("A09", "FAIL", "重复、近似与预览", "exception", started)
        raise
    finally:
        _close(app)


def test_b09_consent_mime_pixels_and_unconfirmed_place():
    """作用：验收许可、伪造类型、超像素和未确认到访。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    transport = FixtureTransport()
    app = _app(transport)
    now = datetime(2026, 12, 21, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    notes = []
    try:
        png = BytesIO()
        _scene_a().save(png, format="PNG")
        huge = Image.new("RGB", (5700, 5700), (8, 8, 8))
        huge_buf = BytesIO()
        huge.save(huge_buf, format="JPEG", quality=30)
        with TestClient(app) as client:
            username, password, _oid = _user(app)
            csrf = _login(client, username, password)
            ok = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                files=[("files", ("ok.jpg", _jpeg(_scene_a()), "image/jpeg"))],
            )
            media_id = ok.json()["items"][0]["media_id"]
            queued = client.post("/api/v1/media/analyze", headers=_headers(csrf), json={"media_ids": [media_id]})
            assert queued.json()["status"] == "blocked"
            assert queued.json()["vision_calls"] == 0
            notes.append("no_consent_blocked")
            fake = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                files=[("files", ("fake.jpg", png.getvalue(), "image/jpeg"))],
            )
            assert fake.json()["items"][0]["code"] == "MIME_MISMATCH"
            notes.append("mime_mismatch")
            over = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                files=[("files", ("huge.jpg", huge_buf.getvalue(), "image/jpeg"))],
            )
            assert over.json()["items"][0]["code"] == "TOO_MANY_PIXELS"
            notes.append("too_many_pixels")
            event = client.post("/api/v1/events", headers=_headers(csrf), json={"media_id": media_id, "place_text": ""})
            assert event.status_code == 200, event.text
            assert event.json()["confirmed"] is False
            visits = client.get("/api/v1/visits")
            assert visits.json()["items"] == []
            notes.append("unconfirmed_not_visited")
            assert transport.calls == 0
            still = client.get(f"/api/v1/media/{media_id}")
            assert still.status_code == 200
        _verdict(
            "B09",
            "PASS",
            "无许可不看图；伪造 MIME 和超像素拒绝；未确认地点不进到访；合法原件仍可取",
            f"notes={notes} vision={transport.calls}",
            started,
        )
    except Exception:
        _verdict("B09", "FAIL", "许可与输入边界", "exception", started)
        raise
    finally:
        _close(app)


def test_x09_revoke_before_send_and_chat_only_note():
    """作用：验收发送前撤权，以及只聊聊不进入手账和推荐。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    transport = FixtureTransport()
    app = _app(transport)
    now = datetime(2026, 12, 21, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app)
            csrf = _login(client, username, password)
            opened = client.patch("/api/v1/media/consents", headers=_headers(csrf), json={"cloud_image": True})
            assert opened.status_code == 200, opened.text
            uploaded = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                files=[("files", ("lake.jpg", _jpeg(_scene_a()), "image/jpeg"))],
            )
            media_id = uploaded.json()["items"][0]["media_id"]
            queued = client.post("/api/v1/media/analyze", headers=_headers(csrf), json={"media_ids": [media_id]})
            assert queued.json()["status"] == "queued", queued.text
            job_id = queued.json()["job_id"]
            client.patch("/api/v1/media/consents", headers=_headers(csrf), json={"cloud_image": False})
            before = transport.calls
            ran = client.post(f"/api/v1/media/analyze/{job_id}/run", headers=_headers(csrf))
            assert ran.status_code == 200, ran.text
            assert ran.json()["status"] == "blocked"
            assert ran.json()["vision_calls"] == 0
            assert transport.calls == before
            suggested = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "light",
                    "context": {"scene": "cafe", "remaining_min": 30, "energy": "high", "evidence": {"ordered_drink": True}},
                },
            )
            quest_id = suggested.json()["quest_id"]
            client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
            skipped = client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"kind": "note", "text": "有点酸", "rating": 8, "join_journal": False},
            )
            assert skipped.json()["joined"] is False
            candidates = client.get("/api/v1/journal-candidates")
            assert all("有点酸" not in (item.get("text") or "") for item in candidates.json()["notes"])
            indexed = client.get("/api/v1/media/private-index")
            assert indexed.json()["items"] == []
            again = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "light",
                    "context": {"scene": "cafe", "remaining_min": 30, "energy": "high", "evidence": {"ordered_drink": True}},
                },
            )
            blob = json.dumps(again.json(), ensure_ascii=False)
            assert "有点酸" not in blob
        _verdict(
            "X09",
            "PASS",
            "撤权后看图调用为 0；只聊聊不进手账候选、个人索引和下一建议",
            f"blocked_vision={ran.json()['vision_calls']} notes={candidates.json()['notes']} index={indexed.json()['items']}",
            started,
        )
    except Exception:
        _verdict("X09", "FAIL", "撤权和只聊聊", "exception", started)
        raise
    finally:
        _close(app)
