"""行程内旅行记忆。原话按用户隔离，检索用关键词而不是向量。"""
import json  # 回执只存编号和版本
import re  # 敏感信息和分页拆句
import uuid  # 记忆编号
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text  # 手写 SQL，和行级安全放在一起

from app.services.trips import TripError, bind_user, read_trip  # 看不见别人的旅行

KINDS = {"scene", "opinion", "move", "visit", "action", "detail", "feeling"}
STATUSES = {"experienced", "opinion", "planned", "skipped", "uncertain"}
USABLE = {"experienced", "opinion"}
SENSITIVE = re.compile(r"(?i)(?:\d{11,}|验证码|证件号|手机号|订单号|access_token|api.?key|sk-[\w-]{12,})")
GENERATE_MARK = re.compile(
    r"(给这趟旅行做本手账|做本手账|做一本手账|生成手账|把这趟做成手账|做成手账|做成一本手账|做成整本手账|生成这次旅行的手账|用它做一本手账)"
)
SPLIT_MARK = re.compile(r"(?:(?<=[。！？])|(?<=[，,]))(?=(?:后来|然后|接着|随后|今天|明天|后天|昨天))")
DAY_MARK = re.compile(r"(今天|明天|后天|昨天|(\d{4}-\d{2}-\d{2}))")
ZONE = ZoneInfo("Asia/Shanghai")


def record_moments(runtime, owner_id, trip_id, spoken: str, source="chat", source_ref="", day="", source_id="", pin=False) -> dict:
    """作用：把本轮连续原话收成记忆。空请求句不入库。
    输入：runtime、owner_id、trip_id、spoken、来源。
    输出：新增条目。旅行不存在时 404。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    events = split_events(runtime, spoken, day)
    return record_events(runtime, owner_id, trip_id, events, source=source, source_ref=source_ref, source_id=source_id, pin=pin)


def record_quotes(runtime, owner_id, trip_id, quotes: list[str], source="chat", source_ref="", day="", source_id="", pin=False) -> dict:
    """作用：把已经核对过的原话写入记忆。重复原话不新增。
    输入：runtime、owner_id、trip_id、quotes、来源。
    输出：新增或保留的条目。
    """
    events = []
    inherited = day
    for quote in quotes:
        found = day or _day_of(runtime, quote, inherited)
        if found:
            inherited = found
        events.append({"quote": quote, "day": found, "status": _status(quote), "kind": _kind(quote), "node": ""})
    return record_events(runtime, owner_id, trip_id, events, source=source, source_ref=source_ref, source_id=source_id, pin=pin)


def record_events(runtime, owner_id, trip_id, events: list[dict], source="chat", source_ref="", source_id="", pin=False) -> dict:
    """作用：按事件写入记忆。同一来源重复投递只回放回执。
    输入：runtime、归属、行程、事件列表、来源。
    输出：新增或保留的条目。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    if not source_id:
        source_id = f"local-{uuid.uuid4().hex}"
    replayed = _receipt(runtime, owner_id, trip_id, source_id)
    if replayed is not None:
        return {**replayed, "replayed": True}
    if not capture_enabled(runtime, owner_id, trip_id) and source in {"chat", "generate"}:
        return {"items": [], "revision": memory_revision(runtime, owner_id, trip_id), "captured": False}
    if not events:
        return {"items": [], "revision": memory_revision(runtime, owner_id, trip_id)}
    items = []
    now = _now(runtime)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        seq = conn.execute(
            text("SELECT coalesce(max(seq), 0) FROM app.journal_moments WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).scalar_one()
        for event in events:
            quote = str(event.get("quote") or "").strip()
            if not quote:
                continue
            if SENSITIVE.search(quote):
                raise TripError(422, "SENSITIVE")
            dup = conn.execute(
                text(
                    """
                    SELECT public_id, version FROM app.journal_moments
                    WHERE trip_id = :trip AND quote = :quote AND omitted = false
                    """
                ),
                {"trip": trip_id, "quote": quote},
            ).mappings().first()
            if dup is not None:
                items.append({"id": dup["public_id"], "action": "keep", "quote": quote, "version": int(dup["version"])})
                continue
            seq += 1
            public_id = f"m{seq}"
            moment_id = uuid.uuid4()
            status = event.get("status") if event.get("status") in STATUSES else _status(quote)
            kind = event.get("kind") if event.get("kind") in KINDS else _kind(quote)
            day = str(event.get("day") or "")
            conn.execute(
                text(
                    """
                    INSERT INTO app.journal_moments (
                      environment, id, owner_id, trip_id, public_id, version, seq, quote, kind, status,
                      day, place, source, source_ref, omitted, node, pinned, source_id, occurred_on, message_at
                    )
                    VALUES (
                      :environment, :id, :owner, :trip, :public_id, 1, :seq, :quote, :kind, :status,
                      :day, :place, :source, :source_ref, false, :node, :pinned, :source_id, :occurred_on, :message_at
                    )
                    """
                ),
                {
                    "environment": runtime.environment,
                    "id": moment_id,
                    "owner": owner_id,
                    "trip": trip_id,
                    "public_id": public_id,
                    "seq": seq,
                    "quote": quote,
                    "kind": kind,
                    "status": status,
                    "day": day,
                    "place": _place(quote),
                    "source": source,
                    "source_ref": source_ref or "",
                    "node": str(event.get("node") or "")[:48],
                    "pinned": bool(pin or event.get("pinned")),
                    "source_id": source_id or "",
                    "occurred_on": day,
                    "message_at": now,
                },
            )
            items.append({"id": public_id, "action": "add", "quote": quote, "version": 1})
        _bump(conn, runtime, owner_id, trip_id, source_id)
    saved = {"items": items, "revision": memory_revision(runtime, owner_id, trip_id)}
    from app.qa_events import emit

    for item in items:
        emit("record", source=str(item.get("id") or ""), version=str(item.get("version") or 1), commit_ref=str(item.get("id") or ""), moment=str(item.get("id") or ""), trip_id=str(trip_id))
    if source_id:
        _save_receipt(runtime, owner_id, trip_id, source_id, saved)
    return saved


def apply_changes(runtime, owner_id, trip_id, spoken: str, changes: list[dict], source_id="", allow_capture=True, pin=False) -> dict:
    """作用：按 V3 journal_record 契约提交本轮全部变化。quote 必须是本轮连续原文。
    输入：runtime、归属、行程、本轮原话、changes、来源编号。
    输出：revision 与条目编号。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    if source_id:
        replayed = _receipt(runtime, owner_id, trip_id, source_id)
        if replayed is not None:
            return {**replayed, "replayed": True}
    if not isinstance(changes, list) or not changes:
        raise TripError(422, "INVALID_INPUT")
    if not allow_capture and any(str(item.get("action") or "") != "omit" for item in changes):
        raise TripError(403, "CAPTURE_OFF")
    results = []
    seen = set()
    now = _now(runtime)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        seq = conn.execute(
            text("SELECT coalesce(max(seq), 0) FROM app.journal_moments WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).scalar_one()
        for raw in changes:
            action = str(raw.get("action") or "")
            quote = str(raw.get("quote") or "")
            target = str(raw.get("target") or "")
            node = str(raw.get("node") or "")
            expected = int(raw.get("expected_version") or 0)
            if action not in {"add", "correct", "omit"}:
                raise TripError(422, "INVALID_INPUT")
            if not quote.strip() or quote not in (spoken or ""):
                raise TripError(422, "QUOTE_MISMATCH")
            if action != "omit" and SENSITIVE.search(quote):
                raise TripError(422, "SENSITIVE")
            if action == "add":
                if target or expected != 0:
                    raise TripError(422, "INVALID_INPUT")
                fingerprint = (quote, node, str(raw.get("status") or ""))
                if fingerprint in seen:
                    raise TripError(422, "DUPLICATE")
                seen.add(fingerprint)
                seq += 1
                public_id = f"m{seq}"
                status = raw.get("status") if raw.get("status") in STATUSES else _status(quote)
                kind = raw.get("kind") if raw.get("kind") in KINDS else _kind(quote)
                day = _day_of(runtime, quote, "")
                conn.execute(
                    text(
                        """
                        INSERT INTO app.journal_moments (
                          environment, id, owner_id, trip_id, public_id, version, seq, quote, kind, status,
                          day, place, source, source_ref, omitted, node, pinned, source_id, occurred_on, message_at
                        )
                        VALUES (
                          :environment, :id, :owner, :trip, :public_id, 1, :seq, :quote, :kind, :status,
                          :day, :place, 'chat', :source_id, false, :node, :pinned, :source_id, :occurred_on, :message_at
                        )
                        """
                    ),
                    {
                        "environment": runtime.environment,
                        "id": uuid.uuid4(),
                        "owner": owner_id,
                        "trip": trip_id,
                        "public_id": public_id,
                        "seq": seq,
                        "quote": quote,
                        "kind": kind,
                        "status": status,
                        "day": day,
                        "place": _place(quote),
                        "source_id": source_id or "",
                        "node": node[:48],
                        "pinned": bool(pin),
                        "occurred_on": day,
                        "message_at": now,
                    },
                )
                results.append({"id": public_id, "version": 1, "action": "add"})
            else:
                row = conn.execute(
                    text("SELECT id, public_id, version, node, day FROM app.journal_moments WHERE trip_id = :trip AND public_id = :pid AND omitted = false"),
                    {"trip": trip_id, "pid": target},
                ).mappings().first()
                if row is None or int(row["version"]) != expected:
                    raise TripError(409, "VERSION_CONFLICT")
                version = int(row["version"]) + 1
                if action == "omit":
                    conn.execute(
                        text(
                            """
                            UPDATE app.journal_moments
                            SET omitted = true, quote = '', node = '', day = '', occurred_on = '', pinned = false,
                                version = :version, source_id = :source_id, withdrawn_at = :withdrawn
                            WHERE id = :id
                            """
                        ),
                        {"version": version, "source_id": source_id or "", "withdrawn": now, "id": row["id"]},
                    )
                else:
                    status = raw.get("status") if raw.get("status") in STATUSES else _status(quote)
                    kind = raw.get("kind") if raw.get("kind") in KINDS else _kind(quote)
                    day = _day_of(runtime, quote, row["day"] or "")
                    conn.execute(
                        text(
                            """
                            UPDATE app.journal_moments
                            SET version = :version, node = :node, day = :day, occurred_on = :day, status = :status,
                                kind = :kind, quote = :quote, place = :place, source_id = :source_id
                            WHERE id = :id
                            """
                        ),
                        {
                            "version": version,
                            "node": node or row["node"] or "",
                            "day": day,
                            "status": status,
                            "kind": kind,
                            "quote": quote,
                            "place": _place(quote),
                            "source_id": source_id or "",
                            "id": row["id"],
                        },
                    )
                results.append({"id": row["public_id"], "version": version, "action": action})
        _bump(conn, runtime, owner_id, trip_id, source_id)
    saved = {"items": results, "revision": memory_revision(runtime, owner_id, trip_id)}
    from app.qa_events import emit

    for item in results:
        if item.get("action") == "add":
            emit(
                "record",
                source=str(item.get("id") or ""),
                version=str(item.get("version") or 1),
                commit_ref=str(item.get("id") or ""),
                moment=str(item.get("id") or ""),
                trip_id=str(trip_id),
            )
    if source_id:
        _save_receipt(runtime, owner_id, trip_id, source_id, saved)
    return saved


def preview_correct(runtime, owner_id, trip_id, spoken: str) -> dict:
    """作用：预览把最近一条或点名的原话改成用户更正后的句子。此时不写库。
    输入：runtime、owner_id、trip_id、spoken。
    输出：修改前后。
    """
    found = _correct_target(runtime, owner_id, trip_id, spoken)
    return {
        "trip_id": str(trip_id),
        "moment_id": found["id"],
        "before": found["quote"],
        "after": found["after"],
        "facts_unchanged": False,
    }


def apply_correct(runtime, owner_id, trip_id, preview: dict) -> dict:
    """作用：用户确认后更正原话，并同步手账里引用这句的片段。
    输入：runtime、owner_id、trip_id、preview。
    输出：更正结果。
    """
    moment_id = str(preview.get("moment_id") or "")
    after = str(preview.get("after") or "").strip()
    before = str(preview.get("before") or "")
    if not moment_id or not after:
        raise TripError(422, "INVALID_INPUT")
    if SENSITIVE.search(after):
        raise TripError(422, "SENSITIVE")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT id, quote, version FROM app.journal_moments WHERE trip_id = :trip AND public_id = :pid AND omitted = false"),
            {"trip": trip_id, "pid": moment_id},
        ).mappings().first()
        if row is None:
            raise TripError(404, "NOT_FOUND")
        source_row = conn.execute(
            text("SELECT source, source_ref FROM app.journal_moments WHERE id = :id"),
            {"id": row["id"]},
        ).mappings().first()
        conn.execute(
            text("UPDATE app.journal_moments SET quote = :quote, version = version + 1, place = :place, kind = :kind WHERE id = :id"),
            {"quote": after, "place": _place(after), "kind": _kind(after), "id": row["id"]},
        )
        if source_row and str(source_row.get("source") or "") == "quest" and source_row.get("source_ref"):
            conn.execute(
                text("UPDATE app.quest_materials SET body = :body WHERE quest_id = :quest AND revoked_at IS NULL"),
                {"body": after, "quest": source_row["source_ref"]},
            )
        _bump(conn, runtime, owner_id, trip_id, "")
    _sync_journal_quote(runtime, owner_id, trip_id, before or row["quote"], after)
    return {"moment_id": moment_id, "before": before or row["quote"], "after": after, "version": int(row["version"]) + 1}


def omit_moments(runtime, owner_id, trip_id, query: str) -> dict:
    """作用：从手账拿掉匹配的原话，不删旅行记录。
    输入：runtime、owner_id、trip_id、query。
    输出：被省略的编号。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    needle = (query or "").strip()
    if not needle:
        raise TripError(422, "INVALID_INPUT")
    now = _now(runtime)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text("SELECT id, public_id, quote, version FROM app.journal_moments WHERE trip_id = :trip AND omitted = false"),
            {"trip": trip_id},
        ).mappings().all()
        chosen = [row for row in rows if needle in row["quote"] or needle in row["public_id"]]
        if not chosen:
            from app.journal.match import ngrams, score_blob, unique_best

            tokens = ngrams(needle)
            scored = [(score_blob(tokens, str(row["quote"] or "")), row) for row in rows]
            hit = unique_best(scored)
            if hit is None and any(score > 0 for score, _row in scored):
                return {"items": [], "ambiguous": True, "revision": memory_revision(runtime, owner_id, trip_id)}
            if hit is not None:
                chosen = [hit]
        items = []
        for row in chosen:
            conn.execute(
                text(
                    """
                    UPDATE app.journal_moments
                    SET omitted = true, version = version + 1, withdrawn_at = :withdrawn, pinned = false
                    WHERE id = :id
                    """
                ),
                {"id": row["id"], "withdrawn": now},
            )
            items.append({"id": row["public_id"], "action": "omit", "version": int(row["version"]) + 1, "quote": row["quote"]})
        if items:
            _bump(conn, runtime, owner_id, trip_id, "")
    if items:
        from app.journal.book import drop_journal_refs

        for item in items:
            drop_journal_refs(runtime, owner_id, trip_id, item["id"])
    return {"items": items, "revision": memory_revision(runtime, owner_id, trip_id)}


def omit_source(runtime, owner_id, trip_id, source_ref: str) -> dict:
    """作用：按来源编号拿掉手账记忆，旅行完成记录仍保留。
    输入：runtime、owner_id、trip_id、source_ref。
    输出：被省略的编号。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    needle = str(source_ref or "").strip()
    if not needle:
        raise TripError(422, "INVALID_INPUT")
    now = _now(runtime)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        items = omit_source_conn(conn, runtime, owner_id, trip_id, needle, now)
    return {"items": items, "revision": memory_revision(runtime, owner_id, trip_id)}


def omit_source_conn(conn, runtime, owner_id, trip_id, source_ref: str, now) -> list[dict]:
    """作用：在已有事务里按来源编号省略手账记忆。
    输入：连接、runtime、归属、行程、来源编号、时刻。
    输出：被省略的条目。
    """
    rows = conn.execute(
        text("SELECT id, public_id, version FROM app.journal_moments WHERE trip_id = :trip AND source_ref = :ref AND omitted = false"),
        {"trip": trip_id, "ref": source_ref},
    ).mappings().all()
    items = []
    for row in rows:
        conn.execute(
            text(
                """
                UPDATE app.journal_moments
                SET omitted = true, quote = '', version = version + 1, withdrawn_at = :withdrawn, pinned = false
                WHERE id = :id
                """
            ),
            {"id": row["id"], "withdrawn": now},
        )
        items.append({"id": row["public_id"], "action": "omit", "version": int(row["version"]) + 1})
    if items:
        _bump(conn, runtime, owner_id, trip_id, "")
    return items


def restore_quest_moment(runtime, owner_id, trip_id, quote: str, quest_id) -> dict:
    """作用：重新加入手账时恢复原来源的记忆，避免再插一条。
    输入：runtime、归属、行程、原话、任务编号。
    输出：恢复或新收的条目。
    """
    spoken = (quote or "").strip()
    if not spoken:
        return {"items": [], "revision": memory_revision(runtime, owner_id, trip_id)}
    source_ref = str(quest_id)
    restored = None
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        active = conn.execute(
            text(
                """
                SELECT public_id, version FROM app.journal_moments
                WHERE trip_id = :trip AND source_ref = :ref AND omitted = false
                ORDER BY seq DESC LIMIT 1
                """
            ),
            {"trip": trip_id, "ref": source_ref},
        ).mappings().first()
        if active is not None:
            restored = {"id": active["public_id"], "action": "keep", "quote": spoken, "version": int(active["version"])}
        else:
            omitted = conn.execute(
                text(
                    """
                    SELECT id, public_id, version FROM app.journal_moments
                    WHERE trip_id = :trip AND source_ref = :ref AND omitted = true
                    ORDER BY seq DESC LIMIT 1
                    """
                ),
                {"trip": trip_id, "ref": source_ref},
            ).mappings().first()
            if omitted is not None:
                conn.execute(
                    text(
                        """
                        UPDATE app.journal_moments
                        SET omitted = false, quote = :quote, version = version + 1, withdrawn_at = NULL, pinned = false
                        WHERE id = :id
                        """
                    ),
                    {"id": omitted["id"], "quote": spoken},
                )
                _bump(conn, runtime, owner_id, trip_id, "")
                restored = {"id": omitted["public_id"], "action": "restore", "quote": spoken, "version": int(omitted["version"]) + 1}
    if restored is not None:
        return {"items": [restored], "revision": memory_revision(runtime, owner_id, trip_id)}
    return harvest_quest_material(runtime, owner_id, trip_id, spoken, quest_id)


def undo_last(runtime, owner_id, trip_id) -> dict:
    """作用：撤销最近一次随行记录。只拿掉那一轮写入的条目。
    输入：runtime、owner_id、trip_id。
    输出：被撤销的编号。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    source_id = _last_source(runtime, owner_id, trip_id)
    if not source_id:
        raise TripError(422, "NOTHING_TO_UNDO")
    now = _now(runtime)
    items = []
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT id, public_id, version FROM app.journal_moments
                WHERE trip_id = :trip AND source_id = :source AND omitted = false
                """
            ),
            {"trip": trip_id, "source": source_id},
        ).mappings().all()
        for row in rows:
            conn.execute(
                text(
                    """
                    UPDATE app.journal_moments
                    SET omitted = true, quote = '', version = version + 1, withdrawn_at = :withdrawn, pinned = false
                    WHERE id = :id
                    """
                ),
                {"id": row["id"], "withdrawn": now},
            )
            items.append({"id": row["public_id"], "action": "undo", "version": int(row["version"]) + 1})
        conn.execute(
            text(
                """
                UPDATE app.journal_capture SET last_source_id = '', revision = revision + 1, updated_at = now()
                WHERE trip_id = :trip
                """
            ),
            {"trip": trip_id},
        )
    return {"items": items, "revision": memory_revision(runtime, owner_id, trip_id)}


def pin_moment(runtime, owner_id, trip_id, moment_id: str, pinned: bool = True) -> dict:
    """作用：记下用户明确要求必写或不强制。
    输入：runtime、归属、行程、记忆编号、是否必写。
    输出：更新后的条目。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT id, public_id, version FROM app.journal_moments WHERE trip_id = :trip AND public_id = :pid AND omitted = false"),
            {"trip": trip_id, "pid": moment_id},
        ).mappings().first()
        if row is None:
            raise TripError(404, "NOT_FOUND")
        conn.execute(
            text("UPDATE app.journal_moments SET pinned = :pinned, version = version + 1 WHERE id = :id"),
            {"pinned": bool(pinned), "id": row["id"]},
        )
        _bump(conn, runtime, owner_id, trip_id, "")
    recalled = recall_moments(runtime, owner_id, trip_id, view="details", ids=[moment_id])
    return {"item": recalled["items"][0], "revision": recalled["revision"]}


def recall_bound_sources(runtime, owner_id, trip_id, refs: list[str]) -> list[dict]:
    """作用：按手账段落保存的有序来源读取当前有效原话。
    输入：runtime、归属、行程、段落来源编号。
    输出：仍可见且已授权的原话，顺序与段落来源一致。
    """
    recalled = recall_moments(runtime, owner_id, trip_id)
    by_id = {}
    by_source: dict[str, list[dict]] = {}
    for item in recalled.get("items") or []:
        by_id[str(item.get("id") or "")] = item
        source_ref = str(item.get("source_ref") or "")
        if source_ref:
            by_source.setdefault(source_ref, []).append(item)
    found = []
    seen = set()
    for ref in refs:
        key = str(ref or "")
        if not key:
            continue
        item = by_id.get(key)
        if item is None:
            matched = by_source.get(key) or []
            item = matched[0] if len(matched) == 1 else None
        if item is None:
            continue
        ident = str(item.get("id") or "")
        if not ident or ident in seen:
            continue
        seen.add(ident)
        found.append(item)
    return found


def recall_moments(runtime, owner_id, trip_id, query="", include_omitted=False, view="", ids=None) -> dict:
    """作用：按视图召回本趟原话。timeline 给摘要，details 给原话，search 按词，manage 供更正。
    输入：runtime、owner_id、trip_id、query、view、ids。
    输出：时间线。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    wanted = [str(item) for item in (ids or []) if str(item)]
    chosen = (view or "").strip()
    if chosen == "details" and ids is not None and not wanted:
        raise TripError(422, "INVALID_INPUT")
    if chosen == "search" and not (query or "").strip():
        raise TripError(422, "INVALID_INPUT")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        sql = "SELECT * FROM app.journal_moments WHERE trip_id = :trip"
        if not include_omitted:
            sql += " AND omitted = false"
        if chosen and chosen != "manage":
            sql += " AND status IN ('experienced', 'opinion')"
        rows = conn.execute(text(sql + " ORDER BY (day = ''), day, seq"), {"trip": trip_id}).mappings().all()
        blocked = set()
        if not include_omitted:
            blocked = {
                str(item[0])
                for item in conn.execute(
                    text(
                        """
                        SELECT q.id FROM app.quests q
                        WHERE q.trip_id = :trip
                          AND NOT EXISTS (
                            SELECT 1 FROM app.quest_materials m
                            WHERE m.quest_id = q.id AND m.revoked_at IS NULL AND m.allowed_for_journal
                          )
                          AND EXISTS (
                            SELECT 1 FROM app.quest_materials m WHERE m.quest_id = q.id
                          )
                        """
                    ),
                    {"trip": trip_id},
                ).all()
            }
    needle = (query or "").strip().casefold()
    items = []
    for row in rows:
        if str(row.get("source_ref") or "") in blocked:
            continue
        if wanted and row["public_id"] not in wanted:
            continue
        blob = f"{row['quote']} {row['place']} {row['day']} {row.get('node') or ''}".casefold()
        if needle and needle not in blob:
            continue
        items.append(_view(row, chosen))
    return {"items": items, "revision": memory_revision(runtime, owner_id, trip_id), "view": chosen or "timeline"}


def harvest_quest_material(runtime, owner_id, trip_id, quote: str, quest_id, kind="scene") -> dict:
    """作用：把已授权奇遇短评收成记忆。完成任务本身不调用这里。
    输入：runtime、归属、行程、短评、任务编号。
    输出：新增条目。
    """
    spoken = (quote or "").strip()
    if not spoken:
        return {"items": [], "revision": memory_revision(runtime, owner_id, trip_id)}
    day = ""
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT completed_at FROM app.quests WHERE id = :id AND trip_id = :trip"),
            {"id": quest_id, "trip": trip_id},
        ).first()
    if row is not None and row[0] is not None:
        completed = row[0]
        if isinstance(completed, str):
            try:
                completed = datetime.fromisoformat(completed)
            except ValueError:
                completed = None
        if isinstance(completed, datetime):
            if completed.tzinfo is None:
                completed = completed.replace(tzinfo=ZONE)
            day = completed.astimezone(ZONE).date().isoformat()
    return record_moments(runtime, owner_id, trip_id, spoken, source="quest", source_ref=str(quest_id), day=day)


def capture_enabled(runtime, owner_id, trip_id) -> bool:
    """作用：这趟是否开启随行记录。没有设置时默认开启。
    输入：runtime、owner_id、trip_id。
    输出：是否允许新增。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT enabled FROM app.journal_capture WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).first()
    return True if row is None else bool(row[0])


def set_capture(runtime, owner_id, trip_id, enabled: bool) -> dict:
    """作用：打开或关闭这趟的随行记录。关闭后仍可查看和移除既有素材。
    输入：runtime、归属、行程、开关。
    输出：当前开关。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.journal_capture (environment, owner_id, trip_id, enabled, revision, last_source_id)
                VALUES (:environment, :owner, :trip, :enabled, 0, '')
                ON CONFLICT (environment, owner_id, trip_id)
                DO UPDATE SET enabled = :enabled, updated_at = now()
                """
            ),
            {"environment": runtime.environment, "owner": owner_id, "trip": trip_id, "enabled": bool(enabled)},
        )
    return {"trip_id": str(trip_id), "enabled": bool(enabled), "revision": memory_revision(runtime, owner_id, trip_id)}


def split_quotes(spoken: str) -> list[str]:
    """作用：去掉生成请求句，按转折拆成可引用原话。
    输入：spoken。
    输出：原话列表。
    """
    text = (spoken or "").strip("。，、 \n")
    if not text:
        return []
    if not re.search(r"[。！？]$", text):
        text += "。"
    chunks = [item.strip() for item in re.split(r"(?<=[。！？])", text) if item.strip()]
    parts = []
    for chunk in chunks:
        parts.extend(item.strip() for item in SPLIT_MARK.split(chunk) if item.strip())
    out = []
    for part in parts:
        if _is_request(part) and not re.search(r"(很美|去了|走到|走了|坐了|翻到|发呆|看见|看到)", part):
            continue
        if len(part) < 2 or re.fullmatch(r"[。！？“”\"']+", part):
            continue
        out.append(part if re.search(r"[。！？]$", part) else part + "。")
    return out


def split_events(runtime, spoken: str, default_day="") -> list[dict]:
    """作用：把一轮话拆成可独立更正的小事，并按句解析发生日。
    输入：runtime、spoken、缺省发生日。
    输出：事件列表。
    """
    events = []
    inherited = default_day
    for quote in split_quotes(spoken):
        day = _day_of(runtime, quote, inherited)
        if day:
            inherited = day
        events.append({"quote": quote, "day": day, "status": _status(quote), "kind": _kind(quote), "node": ""})
    return events


def memory_revision(runtime, owner_id, trip_id) -> int:
    """作用：当前记忆修订号。写入、更正、省略都会递增。
    输入：runtime、owner_id、trip_id。
    输出：整数。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT revision FROM app.journal_capture WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).first()
        if row is not None:
            return int(row[0])
        return int(
            conn.execute(
                text("SELECT coalesce(max(seq), 0) FROM app.journal_moments WHERE trip_id = :trip"),
                {"trip": trip_id},
            ).scalar_one()
        )


def _revision(runtime, owner_id, trip_id) -> int:
    """作用：兼容旧调用，返回记忆修订号。
    输入：runtime、owner_id、trip_id。
    输出：整数。
    """
    return memory_revision(runtime, owner_id, trip_id)


def _is_request(text: str) -> bool:
    """作用：判断是操作请求而不是经历。
    输入：text。
    输出：是请求为真。
    """
    from app.journal.capture import is_control_speech

    return is_control_speech(text) or bool(re.search(r"(做本手账|生成手账|写成手账|加入手账|写进手账|别写|不要写|改成|写短)", text))


def _kind(quote: str) -> str:
    """作用：按原话选记忆种类。
    输入：quote。
    输出：kind。
    """
    if any(word in quote for word in ("觉得", "喜欢", "讨厌", "美", "轻")):
        return "feeling"
    if any(word in quote for word in ("去了", "坐", "走", "到了")):
        return "visit"
    return "detail"


def _status(quote: str) -> str:
    """作用：计划、取消和评价分开记。评价不推断到访。
    输入：quote。
    输出：status。
    """
    if re.search(r"(想去|打算|推荐|攻略|预计到达|明天去)", quote) and not re.search(r"(去了|走到|坐了|到了)", quote):
        return "planned"
    if re.search(r"(没去|取消|跳过|不去了)", quote):
        return "skipped"
    if any(word in quote for word in ("觉得", "喜欢", "讨厌", "美")) and not re.search(r"(去了|走到|坐了|到了)", quote):
        return "opinion"
    return "experienced"


def _place(quote: str) -> str:
    """作用：从原话里抽出常见地名短串。
    输入：quote。
    输出：地名或空。
    """
    for name in ("苏州河", "外滩", "武康路", "西湖", "断桥", "雷峰塔", "泰山", "青禾"):
        if name in quote:
            return name
    return ""


def _day_of(runtime, quote: str, fallback="") -> str:
    """作用：只在用户说出相对日或明确日期时填写发生日。消息日期不当旅行日。
    输入：runtime、quote、上一句继承的日期。
    输出：YYYY-MM-DD 或空。
    """
    found = DAY_MARK.search(quote or "")
    today = _now(runtime).date()
    if found:
        token = found.group(1)
        if token == "今天":
            return today.isoformat()
        if token == "昨天":
            return (today - timedelta(days=1)).isoformat()
        if token == "明天":
            return (today + timedelta(days=1)).isoformat()
        if token == "后天":
            return (today + timedelta(days=2)).isoformat()
        return token
    return fallback or ""


def _now(runtime) -> datetime:
    """作用：测试可注入时钟。
    输入：runtime。
    输出：带时区的当前时刻。
    """
    clock = getattr(runtime, "clock", None)
    moment = clock() if callable(clock) else datetime.now(ZONE)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=ZONE)
    return moment


def _view(row, view="") -> dict:
    """作用：对外记忆形状。timeline 只给摘要。
    输入：行、视图。
    输出：字典。
    """
    item = {
        "id": row["public_id"],
        "version": int(row["version"]),
        "kind": row["kind"],
        "status": row["status"],
        "day": row["day"] or "",
        "place": row["place"] or "",
        "node": row["node"] if "node" in row.keys() else "",
        "pinned": bool(row["pinned"]) if "pinned" in row.keys() else False,
        "source": row["source"],
        "source_ref": row["source_ref"] or "",
        "source_id": row["source_id"] if "source_id" in row.keys() else "",
        "occurred_on": (row["occurred_on"] if "occurred_on" in row.keys() else row["day"]) or "",
        "recorded_at": (
            row["message_at"].isoformat()
            if "message_at" in row.keys() and row["message_at"] is not None
            else (row["created_at"].isoformat() if "created_at" in row.keys() and row["created_at"] is not None else "")
        ),
        "created_at": (
            row["created_at"].isoformat() if "created_at" in row.keys() and row["created_at"] is not None else ""
        ),
        "omitted": bool(row["omitted"]),
        "summary": (row["quote"] or "")[:36],
    }
    if view != "timeline":
        item["quote"] = row["quote"]
    else:
        item["quote"] = row["quote"]  # 现有页面仍读 quote；摘要同时给出
    return item


def _bump(conn, runtime, owner_id, trip_id, source_id: str) -> None:
    """作用：记忆修订加一，并记下最近一次来源供撤销。
    输入：连接、归属、行程、来源编号。
    输出：无。
    """
    conn.execute(
        text(
            """
            INSERT INTO app.journal_capture (environment, owner_id, trip_id, enabled, revision, last_source_id)
            VALUES (:environment, :owner, :trip, true, 1, :source)
            ON CONFLICT (environment, owner_id, trip_id)
            DO UPDATE SET revision = app.journal_capture.revision + 1,
                          last_source_id = CASE WHEN :source = '' THEN app.journal_capture.last_source_id ELSE :source END,
                          updated_at = now()
            """
        ),
        {"environment": runtime.environment, "owner": owner_id, "trip": trip_id, "source": source_id or ""},
    )


def _last_source(runtime, owner_id, trip_id) -> str:
    """作用：最近一次可撤销的记录来源。
    输入：runtime、归属、行程。
    输出：source_id 或空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT last_source_id FROM app.journal_capture WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).first()
    return str(row[0]) if row and row[0] else ""


def _receipt(runtime, owner_id, trip_id, source_id: str) -> dict | None:
    """作用：同一来源重复投递时回放上次结果。
    输入：runtime、归属、行程、来源编号。
    输出：回执或空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT result FROM app.journal_receipts WHERE trip_id = :trip AND source_id = :source"),
            {"trip": trip_id, "source": source_id},
        ).first()
    if row is None:
        return None
    payload = row[0]
    if isinstance(payload, str):
        payload = json.loads(payload)
    return payload if isinstance(payload, dict) else None


def _save_receipt(runtime, owner_id, trip_id, source_id: str, result: dict) -> None:
    """作用：记下不含原话的回执。
    输入：runtime、归属、行程、来源、结果。
    输出：无。
    """
    slim = {
        "revision": result.get("revision"),
        "items": [{"id": item.get("id"), "version": item.get("version"), "action": item.get("action")} for item in result.get("items") or []],
    }
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.journal_receipts (environment, owner_id, trip_id, source_id, result)
                VALUES (:environment, :owner, :trip, :source, CAST(:result AS jsonb))
                ON CONFLICT (environment, owner_id, trip_id, source_id) DO NOTHING
                """
            ),
            {
                "environment": runtime.environment,
                "owner": owner_id,
                "trip": trip_id,
                "source": source_id,
                "result": json.dumps(slim, ensure_ascii=False),
            },
        )


def _correct_target(runtime, owner_id, trip_id, spoken: str) -> dict:
    """作用：从「我说错了」里找出要改的记忆和新原话。
    输入：runtime、owner_id、trip_id、spoken。
    输出：id、旧句、新句。
    """
    recalled = recall_moments(runtime, owner_id, trip_id, view="manage")
    items = recalled["items"]
    if not items:
        raise TripError(422, "EMPTY_MEMORY")
    target = items[-1]
    for item in items:
        token = item.get("place") or ""
        quote = str(item.get("quote") or "")
        overlap = [piece for piece in re.findall(r"[\u4e00-\u9fff]{2,}", quote) if piece in spoken]
        if (token and token in spoken) or overlap:
            target = item
            break
    quote = str(target.get("quote") or "")
    after = rewrite_corrected_quote(quote, spoken)
    if not after:
        raise TripError(422, "INVALID_INPUT")
    return {"id": target["id"], "quote": quote, "after": after}


def rewrite_corrected_quote(quote: str, spoken: str) -> str:
    """作用：把更正口令落到原句上，不把整句指令写成新原话。
    输入：当前原话、用户更正说法。
    输出：替换后的原话。
    """
    after = quote
    wrong = re.search(r"把([^，。]{1,16})改掉", spoken or "")
    rights = re.findall(r"(?:是|改成|换成)([^，,。]{1,8})", spoken or "")
    right = next((item.strip() for item in reversed(rights) if item.strip() and item.strip() not in quote), "")
    if wrong and right:
        token = wrong.group(1)
        old = ""
        for size in range(min(8, len(quote)), 1, -1):
            hit = next((quote[i : i + size] for i in range(0, len(quote) - size + 1) if quote[i : i + size] in token or token.endswith(quote[i : i + size])), "")
            if hit and re.search(r"[\u4e00-\u9fff]", hit):
                old = hit
                break
        if not old:
            old = next((piece for piece in re.findall(r"[\u4e00-\u9fff]{2,}", token) if piece in quote), "")
        if old and old in quote:
            start = quote.find(old)
            head = quote[:start]
            # 更正短语自带谓语时，连同原句里紧挨着的旧谓语一起替换，避免拼出重复动作。
            if right and right[0] in head[-6:]:
                span_start = start
                while span_start > 0:
                    prev = quote[span_start - 1]
                    if prev in "把将，。,. ":
                        break
                    if span_start >= 2 and quote[span_start - 2] in "把将":
                        break
                    span_start -= 1
                old = quote[span_start : start + len(old)]
            after = quote.replace(old, right, 1)
    if after == quote:
        clause = ""
        for mark in ("我说错了", "说错了", "写错了", "更正一下", "其实是"):
            if mark in (spoken or ""):
                clause = (spoken or "").split(mark, 1)[-1]
                break
        clause = clause.strip(" ，,。")
        if clause.startswith("是"):
            clause = clause[1:].strip()
        if clause and "帮我" not in clause and "改掉" not in clause and len(clause) <= max(len(quote) + 8, 24):
            after = clause
    if after and not re.search(r"[。！？]$", after):
        after += "。"
    return after


def _sync_journal_quote(runtime, owner_id, trip_id, before: str, after: str) -> None:
    """作用：手账片段里引用旧原话的，改成新原话，展示文案不动。
    输入：runtime、归属、行程、旧句、新句。
    输出：无。
    """
    from app.journal.book import latest_book_id
    from app.journal.service import patch_journal, read_journal

    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        return
    current = read_journal(runtime, owner_id, journal_id)
    book = current.get("book")
    compose = current.get("compose") or {}
    changed = False
    if isinstance(book, dict):
        for page in book.get("pages") or []:
            page_compose = page.get("compose") or {}
            for section in page_compose.get("sections") or []:
                original = str(section.get("originalText") or "")
                content = str(section.get("content") or "")
                if original == before or before in original or content == before or before in content:
                    if before and before in original:
                        section["originalText"] = original.replace(before, after)
                    elif original == before:
                        section["originalText"] = after
                    if before and before in content:
                        section["content"] = content.replace(before, after)
                    elif content == before or before[:8] in content:
                        section["content"] = after
                    changed = True
            page["compose"] = page_compose
    for section in compose.get("sections") or []:
        original = str(section.get("originalText") or "")
        content = str(section.get("content") or "")
        if original == before or before in original or content == before or before in content:
            if before and before in original:
                section["originalText"] = original.replace(before, after)
            elif original == before:
                section["originalText"] = after
            if before and before in content:
                section["content"] = content.replace(before, after)
            elif content == before or before[:8] in content:
                section["content"] = after
            changed = True
    if changed:
        patch_journal(runtime, owner_id, journal_id, f'"{current["revision"]}"', {"compose": compose, "book": book})
