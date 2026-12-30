"""M10 验收。

A10
要测试什么：
    纸张与明信片分别渲染 1 张和 4 张图。
    改字、换图、保存、重开，edits 不丢失。
    PNG 文件头和 1080×1440，图层不重叠。
输入什么：
    合成 JPEG、原句、两套模板。
正确输出是什么：
    两页均可导出；重开后正文和槽位仍是手工结果。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m10/A10.json。
结论是什么：
    以实际断言为准。

B10
要测试什么：
    旧塔只在取消记录中，手账不得写成去过。
    超长原句、丢失字体、模型超时、已删除素材。
    拒绝看图仍能生成手工版。
输入什么：
    取消地名、长文、font_missing、超时传输、删除后的 media_id。
正确输出是什么：
    visited_places 不含旧塔；警告、可编辑、缺图提示；看图次数为 0。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m10/B10.json。
结论是什么：
    以实际断言为准。

X10
要测试什么：
    从第 1 版启动增强后手工写入第 2 版，晚到结果不得改第 2 版。
    未核价、未结算、35 分预留两次、质检不合格、取消。
输入什么：
    注入预留 35 分、质量分、脚本化超时与取消。
正确输出是什么：
    当前修订仍为手改版；超预算与未知价格不发送；基础 PNG 可导出。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m10/X10.json。
结论是什么：
    以实际断言为准。
"""
import json  # 验收 JSON
import os  # 阶段环境
import time  # 耗时
import uuid  # 用户名
from io import BytesIO  # JPEG 和 PNG
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import text

from app.ai.transport import FixtureTransport, Outcome, ScriptedTransport
from app.core.settings import ROOT
from app.main import create_app
from app.services.accounts import provision_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m10"
ZONE = ZoneInfo("Asia/Shanghai")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
LONG_NOTE = "坐在窗边听雨，挺舒服。" * 40  # 远超一页容量，禁止静默裁切


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：写入一条 M10 验收。
    输入：用例编号和结果。
    输出：无。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "M10",
        "case_id": case_id,
        "profile": "fixture",
        "commit": "none",
        "config_digest": "m10",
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
    """作用：M10 fixture 环境。
    输入：无。
    输出：环境字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M10"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app(transport=None):
    """作用：创建带夹具传输的 M10 应用。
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


def _headers(csrf: str, match: str | None = None) -> dict[str, str]:
    """作用：CSRF、幂等键和可选 If-Match。
    输入：csrf、match。
    输出：请求头。
    """
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}
    if match is not None:
        headers["If-Match"] = match
    return headers


def _user(app):
    """作用：新账号。
    输入：app。
    输出：用户名、口令、编号。
    """
    username = f"jn-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    with app.state.runtime.engine.connect() as conn:
        owner_id = conn.execute(text("SELECT id FROM app.user_credentials(:username)"), {"username": username}).scalar_one()
    return username, password, owner_id


def _color_jpeg(color: tuple[int, int, int], mark: str) -> bytes:
    """作用：合成一张可区分的 JPEG。
    输入：color、mark。
    输出：字节。
    """
    image = Image.new("RGB", (240, 180), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 80, 80), fill=(255, 255, 255))
    draw.text((30, 100), mark, fill=(0, 0, 0))
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _upload(client, csrf, files: list[tuple[str, bytes]]):
    """作用：上传一批图。
    输入：client、csrf、文件列表。
    输出：通过的 media_id。
    """
    payload = [("files", (name, data, "image/jpeg")) for name, data in files]
    uploaded = client.post("/api/v1/media", headers=_headers(csrf), files=payload)
    assert uploaded.status_code == 200, uploaded.text
    items = [item for item in uploaded.json()["items"] if item["status"] == "ok"]
    assert len(items) == len(files), uploaded.text
    return [item["media_id"] for item in items]


def _png_ok(data: bytes) -> tuple[int, int]:
    """作用：核对 PNG 头和画布。
    输入：data。
    输出：宽高。
    """
    assert data[:8] == PNG_MAGIC
    image = Image.open(BytesIO(data))
    assert image.format == "PNG"
    assert image.size == (1080, 1440)
    return image.size


def test_a10_two_templates_edit_and_export():
    """作用：验收两套模板、编辑保存和 PNG 规格。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app)
            csrf = _login(client, username, password)
            one = _upload(client, csrf, [("one.jpg", _color_jpeg((40, 120, 80), "A"))])
            four = _upload(
                client,
                csrf,
                [
                    ("p1.jpg", _color_jpeg((180, 40, 40), "1")),
                    ("p2.jpg", _color_jpeg((40, 40, 180), "2")),
                    ("p3.jpg", _color_jpeg((40, 160, 160), "3")),
                    ("p4.jpg", _color_jpeg((200, 160, 40), "4")),
                ],
            )
            paper = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"media_ids": one, "original_note": "坐在窗边听雨，挺舒服。", "template": "paper"},
            )
            assert paper.status_code == 201, paper.text
            paper_body = paper.json()
            assert paper_body["level"] == "L3"
            assert paper_body["template"] == "paper"
            assert paper_body["revision"] == 1
            edited = client.patch(
                f"/api/v1/journals/{paper_body['journal_id']}",
                headers=_headers(csrf, '"1"'),
                json={"body": "听了一会儿雨，屋里很安静。"},
            )
            assert edited.status_code == 200, edited.text
            assert edited.json()["revision"] == 2
            assert edited.json()["original_note"] == "坐在窗边听雨，挺舒服。"
            assert edited.json()["body"] == "听了一会儿雨，屋里很安静。"
            reopened = client.get(f"/api/v1/journals/{paper_body['journal_id']}")
            assert reopened.status_code == 200
            assert reopened.json()["edits"]["body"] == "听了一会儿雨，屋里很安静。"
            assert reopened.json()["body"] == "听了一会儿雨，屋里很安静。"
            paper_export = client.post(
                f"/api/v1/journals/{paper_body['journal_id']}/exports",
                headers=_headers(csrf),
                json={},
            )
            assert paper_export.status_code == 200, paper_export.text
            assert paper_export.json()["width"] == 1080
            assert paper_export.json()["height"] == 1440
            assert paper_export.json()["png_header"] is True
            assert paper_export.json()["overlap"] is False
            paper_png = client.get(f"/api/v1/journals/{paper_body['journal_id']}/png")
            assert paper_png.status_code == 200
            _png_ok(paper_png.content)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            (ARTIFACTS / "A10-paper.png").write_bytes(paper_png.content)
            postcard = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"media_ids": four, "original_note": "今天还不错", "template": "postcard"},
            )
            assert postcard.status_code == 201, postcard.text
            swapped = list(reversed(four))
            changed = client.patch(
                f"/api/v1/journals/{postcard.json()['journal_id']}",
                headers=_headers(csrf, '"1"'),
                json={"media_ids": swapped, "body": "四张拼贴，顺序已换。"},
            )
            assert changed.status_code == 200, changed.text
            again = client.get(f"/api/v1/journals/{postcard.json()['journal_id']}")
            assert [item["media_id"] for item in again.json()["items"]] == swapped
            assert again.json()["body"] == "四张拼贴，顺序已换。"
            card_export = client.post(
                f"/api/v1/journals/{postcard.json()['journal_id']}/exports",
                headers=_headers(csrf),
                json={"revision": 2},
            )
            assert card_export.status_code == 200, card_export.text
            assert card_export.json()["template"] == "postcard"
            assert card_export.json()["overlap"] is False
            card_png = client.get(f"/api/v1/journals/{postcard.json()['journal_id']}/png", params={"revision": 2})
            _png_ok(card_png.content)
            (ARTIFACTS / "A10-postcard.png").write_bytes(card_png.content)
        _verdict(
            "A10",
            "PASS",
            "两模板可编辑保存并导出 1080x1440 PNG，重开 edits 不丢失",
            f"paper={paper_body['journal_id'][:8]} postcard_items={len(again.json()['items'])} overlap=false",
            started,
        )
    except Exception:
        _verdict("A10", "FAIL", "两模板可编辑保存并导出", "exception", started)
        raise
    finally:
        _close(app)


def test_b10_cancelled_overflow_font_timeout_deleted_and_no_cloud():
    """作用：验收取消地点、长文、缺字、超时、缺图和拒绝上云。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    transport = ScriptedTransport([Outcome("not_sent"), Outcome("not_sent")])
    app = _app(transport)
    app.state.runtime.font_missing = True
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app)
            csrf = _login(client, username, password)
            media = _upload(client, csrf, [("park.jpg", _color_jpeg((30, 90, 40), "P"))])
            created = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={
                    "media_ids": media,
                    "original_note": "今天去了旧塔，也坐在窗边听雨。",
                    "template": "paper",
                    "place_text": "旧塔",
                    "cancelled_places": ["旧塔"],
                },
            )
            assert created.status_code == 201, created.text
            body = created.json()
            assert "旧塔" not in body["visited_places"]
            assert body["visited_places"] == []
            assert "CANCELLED_PLACE" in body["warnings"]
            assert "去过旧塔" not in (body["companion_note"] or "")
            assert body["place_text"] == ""
            long_page = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"original_note": LONG_NOTE, "template": "paper"},
            )
            assert long_page.status_code == 201, long_page.text
            long_id = long_page.json()["journal_id"]
            assert long_page.json()["original_note"] == LONG_NOTE
            exported = client.post(f"/api/v1/journals/{long_id}/exports", headers=_headers(csrf), json={})
            assert exported.status_code == 200, exported.text
            assert "TEXT_OVERFLOW" in exported.json()["warnings"]
            assert "FONT_MISSING" in exported.json()["warnings"]
            shortened = client.patch(
                f"/api/v1/journals/{long_id}",
                headers=_headers(csrf, '"1"'),
                json={"body": "听雨。"},
            )
            assert shortened.status_code == 200, shortened.text
            assert shortened.json()["body"] == "听雨。"
            assert shortened.json()["original_note"] == LONG_NOTE
            enhance = client.post(
                f"/api/v1/journals/{long_id}/enhancements",
                headers=_headers(csrf, '"2"'),
                json={"kind": "text"},
            )
            assert enhance.status_code == 202, enhance.text
            ran = client.post(
                f"/api/v1/journals/{long_id}/enhancements/{enhance.json()['job_id']}/run",
                headers=_headers(csrf),
            )
            assert ran.status_code == 200, ran.text
            assert ran.json()["status"] == "blocked"
            assert ran.json()["reason"] == "TIMEOUT"
            still = client.patch(
                f"/api/v1/journals/{long_id}",
                headers=_headers(csrf, '"2"'),
                json={"body": "超时后仍可手改。"},
            )
            assert still.status_code == 200, still.text
            deleted = client.delete(f"/api/v1/media/{media[0]}", headers=_headers(csrf))
            assert deleted.status_code == 200, deleted.text
            missing = client.post(
                f"/api/v1/journals/{body['journal_id']}/exports",
                headers=_headers(csrf),
                json={},
            )
            assert missing.status_code == 200, missing.text
            assert "MISSING_MEDIA" in missing.json()["warnings"]
            missing_png = client.get(f"/api/v1/journals/{body['journal_id']}/png")
            _png_ok(missing_png.content)
            handmade = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"media_ids": [], "original_note": "今天还不错", "template": "paper"},
            )
            assert handmade.status_code == 201, handmade.text
            assert handmade.json()["level"] == "L3"
            hand_png = client.get(f"/api/v1/journals/{handmade.json()['journal_id']}/png")
            _png_ok(hand_png.content)
            assert transport.calls >= 1  # 超时文字支路进入传输，看图仍为零
            vision_before = transport.calls
            analyze = client.post("/api/v1/media/analyze", headers=_headers(csrf), json={"media_ids": media})
            assert analyze.status_code == 200, analyze.text
            assert analyze.json()["status"] == "blocked"
            assert transport.calls == vision_before
        _verdict(
            "B10",
            "PASS",
            "旧塔不到访、长文警告可手改、缺字超时缺图、拒绝上云仍出 L3",
            f"visited={body['visited_places']} overflow=true missing=true analyze=blocked",
            started,
        )
    except Exception:
        _verdict("B10", "FAIL", "取消地点与降级路径", "exception", started)
        raise
    finally:
        _close(app)


def test_x10_late_enhancement_and_art_budget():
    """作用：验收晚到增强、未核价、预算和质检。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    transport = FixtureTransport()
    app = _app(transport)
    runtime = app.state.runtime
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app)
            csrf = _login(client, username, password)
            media = _upload(client, csrf, [("x.jpg", _color_jpeg((90, 70, 40), "X"))])
            created = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"media_ids": media, "original_note": "坐在窗边听雨，挺舒服。", "template": "paper"},
            )
            assert created.status_code == 201, created.text
            journal_id = created.json()["journal_id"]
            unknown = client.post(
                f"/api/v1/journals/{journal_id}/enhancements",
                headers=_headers(csrf, '"1"'),
                json={"kind": "art"},
            )
            assert unknown.status_code == 202, unknown.text
            assert unknown.json()["status"] == "blocked"
            assert unknown.json()["reason"] == "PRICE_UNKNOWN"
            assert unknown.json()["art_calls"] == 0
            runtime.art_price_verified = True
            runtime.art_reserve_fen = 35
            late = client.post(
                f"/api/v1/journals/{journal_id}/enhancements",
                headers=_headers(csrf, '"1"'),
                json={"kind": "art"},
            )
            assert late.status_code == 202, late.text
            assert late.json()["status"] == "queued"
            edited = client.patch(
                f"/api/v1/journals/{journal_id}",
                headers=_headers(csrf, '"1"'),
                json={"body": "这句是我手改的，不能被晚到背景盖掉。"},
            )
            assert edited.json()["revision"] == 2
            before_calls = transport.calls
            ran = client.post(
                f"/api/v1/journals/{journal_id}/enhancements/{late.json()['job_id']}/run",
                headers=_headers(csrf),
            )
            assert ran.status_code == 200, ran.text
            assert ran.json()["status"] == "stale"
            assert ran.json()["alternate"] is True
            assert transport.calls == before_calls + 1
            current = client.get(f"/api/v1/journals/{journal_id}").json()
            assert current["revision"] == 2
            assert current["body"] == "这句是我手改的，不能被晚到背景盖掉。"
            assert current["level"] == "L3"
            applied = client.post(
                f"/api/v1/journals/{journal_id}/apply",
                headers=_headers(csrf, '"2"'),
                json={"job_id": late.json()["job_id"]},
            )
            assert applied.status_code == 200, applied.text
            assert applied.json()["applied"] is False
            assert applied.json()["alternate"] is True
            assert applied.json()["current"]["revision"] == 2
            assert applied.json()["current"]["body"] == current["body"]
            billed = budget = client.get(f"/api/v1/journals/{journal_id}/budget").json()
            assert billed["settled_fen"] == 35
            assert billed["art_calls"] == 1
            second = client.post(
                f"/api/v1/journals/{journal_id}/enhancements",
                headers=_headers(csrf, '"2"'),
                json={"kind": "art"},
            )
            assert second.status_code == 202, second.text
            assert second.json()["status"] == "blocked"
            assert second.json()["reason"] == "BUDGET"
            assert second.json()["art_calls"] == 0
            other = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"media_ids": media, "original_note": "另一页", "template": "paper"},
            )
            other_id = other.json()["journal_id"]
            runtime.art_unsettled = True
            unsettled = client.post(
                f"/api/v1/journals/{other_id}/enhancements",
                headers=_headers(csrf, '"1"'),
                json={"kind": "art"},
            )
            assert unsettled.json()["status"] == "blocked"
            assert unsettled.json()["reason"] == "BILLING_UNKNOWN"
            runtime.art_unsettled = False
            runtime.art_quality = {"style": 0.5, "quality": 0.5}
            poor = client.post(
                f"/api/v1/journals/{other_id}/enhancements",
                headers=_headers(csrf, '"1"'),
                json={"kind": "art"},
            )
            poor_run = client.post(
                f"/api/v1/journals/{other_id}/enhancements/{poor.json()['job_id']}/run",
                headers=_headers(csrf),
            )
            assert poor_run.json()["status"] == "quality_fail"
            assert client.get(f"/api/v1/journals/{other_id}").json()["level"] == "L3"
            runtime.art_quality = {"style": 0.9, "quality": 0.85}
            cancel_page = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"original_note": "取消增强", "template": "paper"},
            )
            queued = client.post(
                f"/api/v1/journals/{cancel_page.json()['journal_id']}/enhancements",
                headers=_headers(csrf, '"1"'),
                json={"kind": "art"},
            )
            cancelled = client.post(f"/api/v1/jobs/{queued.json()['job_id']}/cancel", headers=_headers(csrf))
            assert cancelled.json()["status"] == "cancelled"
            calls_before = transport.calls
            skipped = client.post(
                f"/api/v1/journals/{cancel_page.json()['journal_id']}/enhancements/{queued.json()['job_id']}/run",
                headers=_headers(csrf),
            )
            assert skipped.json()["status"] == "cancelled"
            assert skipped.json()["art_calls"] == 0
            assert transport.calls == calls_before
            base_png = client.get(f"/api/v1/journals/{journal_id}/png")
            _png_ok(base_png.content)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            (ARTIFACTS / "X10-base.png").write_bytes(base_png.content)
            final_budget = client.get(f"/api/v1/journals/{journal_id}/budget").json()
        _verdict(
            "X10",
            "PASS",
            "手改版保留，未知价格与超预算不发送，基础 PNG 可导出",
            f"revision={current['revision']} settled={final_budget['settled_fen']} calls={final_budget['art_calls']} budget={second.json()['reason']}",
            started,
        )
    except Exception:
        _verdict("X10", "FAIL", "晚到增强与预算", "exception", started)
        raise
    finally:
        _close(app)
