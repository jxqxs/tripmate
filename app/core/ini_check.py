"""应用内配置自检。只读，不创建连接，不打印变量值。"""
import configparser
import os
import re
import sys
from datetime import date, time
from pathlib import Path
from urllib.parse import urlsplit


class CheckError(ValueError):
    """仅存放可安全展示的字段名和检查类别。"""


def require(ok, field):
    """作用：条件不成立时抛出只含类别名的错误。
    输入：ok 为是否通过；field 为类别名。
    输出：无。不通过时抛出 CheckError。
    """
    if not ok:
        raise CheckError(field)


def check(path, env):
    """作用：按契约检查配置，不创建连接。
    输入：path 为 ini 路径；env 为环境变量，可覆盖阶段和档位。
    输出：阶段、档位和生图模式。不合法时抛出 CheckError。
    """
    ini = configparser.ConfigParser(interpolation=None, strict=True)
    with Path(path).open(encoding="utf-8-sig") as stream:
        ini.read_file(stream)
    require(not ini.defaults(), "DEFAULT")
    require(ini["app"]["release"] == "5.0" and ini.getint("app", "schema_version") == 3, "version")
    order = [f"M{i:02}" for i in range(12)]
    stage = env.get("TM_STAGE", ini["app"]["stage"])
    profile = env.get("TM_PROFILE", ini["app"]["profile"])
    require(stage in order and profile in {"fixture", "live"}, "stage/profile")
    n = order.index(stage)

    # 检查依赖必须指向先前模块，且编号与验收用例成组对应。
    require(ini["tools.tuniu"]["train_allowlist"] == "searchLowestPriceTrain,queryTrainDetail" and
            ini["tools.tuniu"]["hotel_allowlist"] == "tuniuHotelSearch,tuniuHotelDetail", "read tools")
    require(set(ini["stages"]) == {m.lower() for m in order}, "stages")
    for i, m in enumerate(order):
        name, deps, cases = [v.strip() for v in ini["stages"][m].split("|")]
        require(name and all(k.strip() in order[:i] for k in deps.split(",") if k.strip()), m)
        require(cases == ",".join(f"{p}{i:02}" for p in "ABX"), m + ".cases")
    require(ini.getint("quality", "required_cases") == 36, "case count")
    # 只允许配置规定的服务主机，避免误把访问令牌交给其他主机。
    for section, key, allowed in (
        ("tools.amap", "origin", "https://restapi.amap.com"),
        ("tools.amap", "weather", "/v3/weather/weatherInfo"),
        ("tools.amap", "poi", "/v5/place/text"),
        ("tools.amap", "nearby", "/v5/place/around"),
        ("tools.amap", "detail", "/v5/place/detail"),
        ("tools.amap", "walking", "/v5/direction/walking"),
        ("mcp.amap", "endpoint", "https://mcp.amap.com/mcp"),
        ("tools.tuniu", "train_url", "https://openapi.tuniu.cn/hybrid/mcp/train"),
        ("tools.tuniu", "hotel_url", "https://openapi.tuniu.cn/hybrid/mcp/hotel"),
        ("observability", "langsmith_endpoint", "https://api.smith.langchain.com"),
        ("model.art", "endpoint_path", "/images/generations"),
    ):
        require(ini[section][key] == allowed, section + "." + key)

    def flag(section, key):
        """作用：读取配置中的布尔项。
        输入：section 为节名；key 为键名。
        输出：布尔值。
        """
        return ini.getboolean(section, key)

    def number(section, key):
        """作用：读取配置中的整数项。
        输入：section 为节名；key 为键名。
        输出：整数。
        """
        return ini.getint(section, key)

    for section, keys in {
        "app": "local_model gpu_required",
        "runtime": "live_mock_fallback allow_external_bookings",
        "mcp": ("allow_unapproved_tools allow_user_supplied_server "
                "auto_cross_transport_retry log_raw_payloads"),
        "orchestration": "order_mutations allow_a2a allow_peer_delegation",
        "privacy": "cross_user_retrieval continuous_tracking private_index_default location_default",
        "skill.explorer": ("allow_plan_write allow_booking allow_direct_supplier_calls "
                           "allow_location_guess material_gap_only_trigger"),
        "proactive": "default_opt_in",
        "rag": "allow_expired",
        "media": "auto_delete_original",
        "observability": "capture_payloads",
        "model.art": "send_original_photos",
        "journal": "export_precise_location",
    }.items():
        for key in keys.split():
            require(not flag(section, key), section + "." + key)
    for section, keys in {
        "privacy": ("revoke_immediately recheck_consent_before_send "
                    "require_private_index_consent require_location_consent"),
        "media": "require_cloud_image_consent strip_exif_before_cloud",
        "planner": "confirmation_required submission_requires_revalidate",
        "journal": "preserve_original preserve_user_edits default_first image_consent_required",
        "observability": "local_usage_ledger langsmith_live hide_inputs hide_outputs",
        "orchestration": "global_budget_shared private_subgraph_state",
        "rag": "require_evidence_ids",
    }.items():
        for key in keys.split():
            require(flag(section, key), section + "." + key)

    # MCP 服务器和传输方式只由应用配置。配置自检不启动进程，不提交任何查询。
    require(ini["tools.amap"]["transport"] in {"rest", "mcp"}, "amap.transport")
    require(ini["tools.amap"]["walking_show_fields"] == "cost", "walking cost")
    require(ini["mcp.rules"]["transport"] in {"direct", "stdio"}, "rules.transport")
    require(ini["mcp.rules"]["allowlist"] == "check_visit_window,summarize_trip_cost",
            "rules.allowlist")
    require(ini["mcp"]["protocol_revision"] == "2025-11-25" and
            ini["mcp"]["sdk_version"] == "1.29.0", "demo version")
    require(ini["mcp"]["schema_drift_action"] == "block_affected_tool", "schema drift")
    require(ini["tools.tuniu"]["auth"] == "oauth21_dcr" and
            ini["mcp.amap"]["auth"] == "query_key", "auth profiles")
    for section in ("tools.tuniu", "mcp.amap"):
        require(ini[section]["transport"] == "streamable_http", section + ".transport")
    for key, val in (("integration_cases", 12), ("journeys", 6), ("mcp_demo_examples", 14)):
        require(number("quality", key) == val, key)
    for section, key in (("mcp","max_list_pages"), ("mcp","max_response_bytes"),
                         ("mcp.rules","timeout_ms"), ("runtime","plan_deadline_s"),
                         ("planner","proposal_ttl_min"), ("runtime","max_batch_mib")):
        require(number(section, key) > 0, key)

    flow = ini["orchestration"]
    require(flow["agents"] == "companion,planner,journal" and flow["supervisor"] == "companion",
            "agent roles")
    require(ini["skill.explorer"]["owner"] == "companion" and
            ini["skill.explorer"]["kind"] == "skill", "explorer")
    require(ini["planner"]["commit_owner"] == "plan_service" and
            ini["planner"]["proposal_owner"] == "planner", "plan writers")
    require(flow["companion_skills"] == "explorer" and
            ini["skill.explorer"]["blind_box_route_owner"] == "planner", "skill routing")
    require(number("skill.explorer", "max_extra_cost_fen") == 0 and
            0 < number("skill.explorer", "max_minutes") <= 20, "on-site limit")
    require(ini["memory"]["long_term_write"] == "confirmed_only", "memory")
    require(ini["journal"]["mode"] == "hybrid", "journal.mode")
    for section in ("companion", "planner", "journal"):
        for key, value in ini[section].items():
            if key.endswith("_route"):
                require("model." + value in ini, section + "." + key)
    for key in ("quiet_start", "quiet_end"):
        time.fromisoformat(ini["proactive"][key])
    require(number("postgres", "vector_dim") == number("model.embed", "dimensions") == 1024,
            "embedding dimension")
    require(1 <= number("model.embed", "batch_size") <= 10, "embedding batch")
    require(0 <= number("rag", "overlap_chars") < number("rag", "chunk_chars"), "chunks")
    require(0 < number("rag", "context_top_k") <= min(number("rag", "lexical_top_k"),
            number("rag", "vector_top_k")) and number("rag", "rrf_k") > 0, "retrieval")
    require(set(ini["explorer.weights"]) == {
        "interest", "context", "novelty", "energy", "feedback", "material_gap"
    }, "weight keys")
    weights = [float(x) for x in ini["explorer.weights"].values()]
    require(len(weights) == 6 and min(weights) >= 0 and abs(sum(weights)-1) < 1e-8, "weights")
    parts = "rules persona profile summary recent memory travel evidence user".split()
    require(sum(number("context", p + "_tokens") for p in parts)
            == number("context", "max_input_tokens"), "context")

    # 背景生图独立计数。看图、文案与可选质检共享文本及视觉配额。
    budgets = {}
    for op in ("chat", "planning", "exploration", "journal", "mixed"):
        vals = [int(x) for x in ini["budgets"][op].split(",")]
        require(len(vals) == 4 and min(vals) >= 0 and vals[0] > 0, "budget." + op)
        budgets[op] = vals
    batch, images = number("media", "vision_batch"), number("media", "max_vision_images")
    require(0 < batch <= images <= number("media", "max_images"), "media")
    require((images + batch - 1)//batch + 2 <= budgets["journal"][0], "vision budget")
    require(all(budgets[k][3] == 0 for k in ("chat", "planning", "exploration")), "art boundary")
    require(max(budgets[k][3] for k in ("journal", "mixed")) <= 2, "art attempts")
    require(0 <= number("budgets", "image_max_cost_fen") <= 60 and
            ini["budgets"]["unknown_billing_action"] == "reconcile_first", "art budget")
    require(number("model.art", "reference_images") == 0 and
            number("model.art", "outputs_per_attempt") == 1, "art payload")
    require(number("redis", "hotel_ttl_s") == number("redis", "train_ttl_s") == 0, "quote TTL")

    # 只检查当前阶段需要的环境变量。错误只报告变量名。
    required = []
    if n >= 1:
        required += ["session_secret", "database_url", "redis_url"]
    if profile == "live" and n >= 2:
        required += ["llm_key", "llm_base", "trace_key"]
    if profile == "live" and n >= 6:
        if flag("tools.amap", "enable_in_live"):
            required += ["map_key" if ini["tools.amap"]["transport"] == "rest" else "map_mcp_key"]
        tuniu_on = flag("tools.tuniu", "enable_in_live") or env.get("TM_TUNIU_ENABLE", "").strip().lower() in {"1", "true", "yes"}  # 临时覆盖也可打开途牛
        if tuniu_on:
            required += ["oauth_vault", "oauth_redirect"]  # 真正启用时才检查保管密钥和回调
    vals = {k: env.get(ini["env"][k], "").strip() for k in required}
    require(all(re.fullmatch(r"[A-Z][A-Z0-9_]{1,64}",name)
                for name in ini["env"].values()), "env alias")
    missing = [ini["env"][k] for k, v in vals.items() if not v or "{" in v or "<" in v]
    require(not missing, "missing env " + ",".join(missing))
    if n >= 1:
        require(len(vals["session_secret"]) >= 32, "session secret")
        for k, allowed in (("database_url", ("postgresql",)), ("redis_url", ("redis", "rediss"))):
            u = urlsplit(vals[k])
            require(u.scheme in allowed and u.hostname, k)
    if "llm_base" in vals:
        require(re.fullmatch(r"https://maas\.qianwenaiapi\.com/compatible-mode/v1/?",
                             vals["llm_base"]), "Qianwen base")
    if "oauth_redirect" in vals:
        u = urlsplit(vals["oauth_redirect"])
        require(u.scheme == "https" and u.hostname and not u.fragment and
                not u.username and not u.password and not u.query and
                u.path == "/api/v1/oauth/tuniu/callback", "OAuth redirect")
    if "oauth_vault" in vals:
        from cryptography.fernet import Fernet  # 保管密钥必须能按 Fernet 使用

        try:
            Fernet(vals["oauth_vault"].encode())  # 只检查格式，不打印密钥
        except Exception:
            require(False, "TM_OAUTH_VAULT_KEY")  # 格式不对就拒绝启动
    art_status = "fixture" if profile == "fixture" else "assets"
    if profile == "live" and n >= 10 and flag("model.art", "enable_in_live"):
        art = ini["model.art"]
        if art["reserve_fen_per_attempt"] and art["price_verified_date"]:
            verified = date.fromisoformat(art["price_verified_date"])
            reserve = number("model.art", "reserve_fen_per_attempt")
            if verified <= date.today() and 0 < reserve <= number("budgets", "image_max_cost_fen"):
                art_status = "configured"
    return stage, profile, art_status


if __name__ == "__main__":
    try:
        stage, profile, art = check(sys.argv[1] if len(sys.argv) > 1 else "config.ini", os.environ)
        print("CONFIG_OK", stage, profile, "art=" + art)
        if profile == "live" and int(stage[1:]) >= 6:
            print("REMOTE_UNVERIFIED: review entitlements, consent and tool manifests")
    except (KeyError, ValueError, TypeError, OSError, configparser.Error) as exc:
        label = str(exc) if isinstance(exc, CheckError) else type(exc).__name__
        sys.exit("CONFIG_FAIL " + label)
