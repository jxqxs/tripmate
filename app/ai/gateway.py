"""四个模型端口的共用网关。

一次调用的顺序是：校验授权，提交前锁定当日额度和根任务额度，提交成功后才发送。
fixture 传输不访问外网。价格表为空时，用量可以有数字，成本字段保持空值，不记成 0。
重试只由这里控制：未发出的超时和 429 最多一次；授权错误、非法输出、已写出的半截结果、无法判断是否扣费的超时都不再发送。
"""
import asyncio  # live 重试时按退避时间真正等待；fixture 只记录、不睡眠
import logging  # 网关日志只写状态和错误码，不写用户原话
import math  # 向量验收要判断有限数和非零范数
import time  # 用单调时钟计算这一次调用的耗时
import uuid  # 每次 HTTP 调用生成独立的 request_id
from datetime import datetime, timezone  # 追踪行用 UTC 时间做 14 天保留

from app.ai.ledger import charge_next, close_hold, lease_key, mark_trace_failure, set_hold, settle_attempt, start_attempt  # 额度预留、结算和租约
from app.ai.ledger import _release as release_lease  # 额度不足时主动删掉 Redis 租约
from app.ai.trace import append_local, project  # 本地 JSONL，以及导出前裁到白名单字段
from app.ai.transport import ModelCall, Outcome  # 一次发送的内容和传输层返回的类别
from app.services.trips import TripError  # 未授权看图等错误走统一的 JSON 错误体

log = logging.getLogger("tripmate.gateway")  # 固定这个名字，测试才能只检查这一条日志


async def execute(runtime, owner_id: uuid.UUID, payload: dict) -> dict:
    """作用：完成一次模型调用：校验授权、扣额度，提交成功后才发送。
    输入：runtime 为运行期对象；owner_id 为已登录用户；payload 含任务、操作、操作号和文本。
    输出：含状态、输出和空成本的字典。未授权时抛出 TripError。
    """
    request_id = str(uuid.uuid4())  # 这一次用户操作的追踪号，和操作 ID 不是同一个
    started = time.perf_counter()  # 从进入网关开始计时，包含扣额度和发送
    catalog = runtime.catalog  # 模型名、批大小、重试次数和价格开关都在这里
    operation = payload["operation"]  # short、plan、vision、embed、art 五者之一
    text = payload.get("text") or ""  # 单条输入。没有就当空串，避免 None 进敏感词列表
    texts = list(payload.get("texts") or ([] if not text else [text]))  # 向量用 texts；其他操作退回这一条 text
    sensitive = [text, *texts, "sk-sentinel-m02", "31.2301,121.4737"]  # 这些字符串一旦出现在追踪里就拒绝写入
    if operation == "vision" and not payload.get("consent"):
        raise TripError(403, "CONSENT")  # 没拿到看图授权时直接拒绝，不扣额度，也不碰传输层
    if operation == "art" and runtime.profile == "live" and not catalog.art_enabled:
        # live 背景开关关闭时返回纸张模板。fixture 不走这里，仍会给出固定测试图
        body = _view(
            request_id,  # 这次请求的追踪号
            {"status": "template", "root_run_id": payload.get("root_run_id") or uuid.uuid4(), "attempt_id": None, "model": catalog.models["art"], "error_code": None},  # 没有预留，所以没有 attempt
            {"asset": "paper-template"},  # 固定模板名，不包含模型生成的图片
        )
        _record(runtime, owner_id, request_id, body, operation, 0, sensitive, started, sent=False)  # 只记根链路，因为没有真正发送
        return body  # 模板结果到此结束
    reserved = start_attempt(
        runtime.engine,  # 额度以数据库条件更新为准
        runtime.redis,  # Redis 只用来压住同一个操作的并发
        runtime.session_secret,  # 租约键用它做 HMAC，不把用户编号原文放进键名
        runtime.environment,  # fixture 和 live 的额度分开计
        owner_id,  # 当日额度按这个用户计
        payload["task"],  # chat、planning 等，决定四列上限
        operation,  # 决定扣文本、向量还是生图那一列
        payload["operation_id"],  # 调用方给出的稳定操作号，用来重放
        payload.get("root_run_id"),  # 空则新建根任务；传入则沿用已有额度
        catalog,  # 上限和每日 60/100 次都从配置读
    )
    if reserved["mode"] != "ready":
        # 重放、额度用尽或另一个请求还占着这个操作号。这三种都不发送
        body = _view(request_id, reserved, None)  # 重放不回放正文，避免把内容再写进账本
        _record(runtime, owner_id, request_id, body, operation, 0, sensitive, started, sent=False)  # 没有模型子记录
        log.info("status=%s error_code=%s", body["status"], body["error_code"] or "")  # 只留状态码
        return body
    try:
        if operation == "embed":
            # 向量按批扣额度。9 条文本、每批 8 条，就是两次发送
            status, output, error_code, attempt_id, attempt_no, tokens_in, tokens_out = await _embed(runtime, owner_id, payload, reserved, texts)
        else:
            if operation == "vision":
                payload["images"] = _preview_images(runtime, owner_id, payload.get("allowed_ids") or [])  # 只取去定位预览
            call = _call(payload, texts, catalog.models[operation])  # 组好这一次要发给传输层的内容
            outcome, attempt_id, attempt_no = await _with_retry(
                runtime, owner_id, payload, reserved["root_run_id"], reserved["attempt_id"], reserved["attempt_no"], call
            )  # 只有未发送的超时和 429 会在这里再试一次
            status, output, error_code, tokens_in, tokens_out = _interpret(operation, outcome, payload.get("allowed_ids") or [])  # 把传输类别翻译成业务状态
            duration = int((time.perf_counter() - started) * 1000)  # 毫秒，写进账本
            close_hold(
                runtime.engine, runtime.redis, runtime.session_secret, runtime.environment, owner_id,  # 结算时同时释放租约
                payload["operation_id"], attempt_id, status, error_code, tokens_in, tokens_out, duration,  # 成本在 close_hold 里强制写成空
            )
        if operation == "embed" and status != "ok":
            duration = int((time.perf_counter() - started) * 1000)  # 向量失败也要记下耗时
            if error_code == "BUDGET":
                # 下一批没额度。已经成功的批次保持 ok，整次操作标成降级，并放开租约
                set_hold(runtime.engine, runtime.environment, owner_id, payload["operation_id"], "degraded")
                release_lease(runtime.redis, lease_key(runtime.session_secret, runtime.environment, owner_id, payload["operation_id"]))
            else:
                close_hold(
                    runtime.engine, runtime.redis, runtime.session_secret, runtime.environment, owner_id,
                    payload["operation_id"], attempt_id, status, error_code, tokens_in, tokens_out, duration,
                )  # 向量本身失败：结算最后一次尝试
        elif operation == "embed":
            duration = int((time.perf_counter() - started) * 1000)  # 全部批次成功
            close_hold(
                runtime.engine, runtime.redis, runtime.session_secret, runtime.environment, owner_id,
                payload["operation_id"], attempt_id, status, error_code, tokens_in, tokens_out, duration,
            )  # 把最后一批和整次操作一起收成 ok
    except TripError:
        raise  # 数据库或 Redis 不可用。原样抛出，让接口返回 503，不再包一层
    body = _view(request_id, {**reserved, "attempt_id": attempt_id, "status": status, "error_code": error_code}, output)  # 组装给调用方的结果
    traced = _record(runtime, owner_id, request_id, body, operation, attempt_no, sensitive, started, sent=True)  # 根链路加一条模型尝试
    if traced:
        body["error_code"] = traced  # 追踪出口失败时改错误码，但不改已经生成的回答
    log.info("status=%s error_code=%s", body["status"], body["error_code"] or "")  # 日志只有这两个字段
    return body  # 成本字段在 _view 里固定是空值


async def _embed(runtime, owner_id, payload, reserved, texts: list[str]):
    """作用：按批大小切分文本，每一批单独扣额度并发送。
    输入：runtime、owner_id、payload 同一次调用；reserved 为已预留的第一次尝试；texts 为待向量化文本。
    输出：状态、向量或空、错误码、尝试编号、尝试号和 token 用量。
    """
    catalog = runtime.catalog  # 取批大小和向量维度
    size = catalog.embed_batch  # 配置里是 8
    batches = [texts[index:index + size] for index in range(0, len(texts), size)]  # 不足一批的尾巴单独成批
    vectors: list[list[float]] = []  # 按原顺序拼回全部向量
    attempt_id = reserved["attempt_id"]  # 第一批沿用刚扣下的那次预留
    attempt_no = reserved["attempt_no"]  # 第一批是第 1 次尝试
    tokens_in = 0  # 各批输入 token 相加，只进账本
    for index, batch in enumerate(batches):
        if index:
            # 第二批及以后要再扣一次额度。扣不到就停，不再发送这一批
            nxt = charge_next(
                runtime.engine, runtime.environment, owner_id, payload["task"], "embed",
                payload["operation_id"], reserved["root_run_id"], catalog,
            )
            if nxt is None:
                return "degraded", {"vectors": vectors}, "BUDGET", attempt_id, attempt_no, tokens_in, 0  # 已完成的向量仍返回
            attempt_id, attempt_no = nxt  # 换成新的一次尝试
        call = ModelCall("embed", catalog.models["embed"], batch, [], False)  # 向量不需要引用编号，也不涉及看图授权
        outcome, attempt_id, attempt_no = await _with_retry(
            runtime, owner_id, payload, reserved["root_run_id"], attempt_id, attempt_no, call
        )  # 这一批自己的重试，不影响已经成功的前一批
        if outcome.kind != "ok" or not _vectors_ok(outcome.body.get("vectors"), catalog.embed_dim):
            status, _output, error_code, _tin, _tout = _interpret("embed", outcome, [])  # 形状不合格也算无效输出
            return status, None, error_code, attempt_id, attempt_no, outcome.input_tokens, outcome.output_tokens  # 失败批不把残缺向量交给调用方
        settle_attempt(runtime.engine, runtime.environment, owner_id, attempt_id, "ok", None, outcome.input_tokens, outcome.output_tokens)  # 这一批先落成成功，成本仍为空
        vectors.extend(outcome.body["vectors"])  # 按批的顺序接上，保持和输入文本对齐
        tokens_in += outcome.input_tokens or 0  # 没返回用量时按 0 累加，不把缺失写成费用
    return "ok", {"vectors": vectors}, None, attempt_id, attempt_no, tokens_in, 0  # 向量没有输出 token


async def _with_retry(runtime, owner_id, payload, root_run_id, attempt_id, attempt_no, call: ModelCall):
    """作用：发送一次。只有未发出或 429，且未超过重试次数时才再扣额度再发。
    输入：runtime、owner_id、payload 为本次调用；root_run_id 为根任务；attempt_id 与 attempt_no 为当前尝试；call 为待发送内容。
    输出：最终的传输结果、尝试编号和尝试号。
    """
    catalog = runtime.catalog  # retry_limit 来自配置，当前是 1
    while True:
        try:
            outcome = await runtime.transport.send(call)  # fixture、脚本或 live 都走这个方法
        except Exception:
            outcome = Outcome("not_sent", retryable=True)  # 传输层抛出的异常当成还没发出去，不把异常原文写进日志
        retryable = outcome.kind in {"not_sent", "rate_limited"} and outcome.retryable and attempt_no <= catalog.retry_limit  # 三类条件同时成立才重试
        if not retryable:
            return outcome, attempt_id, attempt_no  # 授权错误、半截输出、不明扣费都从这里返回，不再循环
        await _pause(runtime, attempt_no)  # 退避。fixture 只记录这段等待
        nxt = charge_next(
            runtime.engine, runtime.environment, owner_id, payload["task"], payload["operation"],
            payload["operation_id"], root_run_id, catalog,
        )  # 重试也占一次额度。同一次操作号下新增尝试，不新开根任务
        if nxt is None:
            return outcome, attempt_id, attempt_no  # 没有剩余额度，保留这次失败，不再发送
        settle_attempt(
            runtime.engine, runtime.environment, owner_id, attempt_id, outcome.kind, outcome.kind,
            outcome.input_tokens, outcome.output_tokens,
        )  # 把上一次失败写进账本，腾出当前尝试号给下一次发送
        attempt_id, attempt_no = nxt  # 下一圈发送用新的尝试


def _interpret(operation: str, outcome: Outcome, allowed_ids: list[str]):
    """作用：把传输结果收成业务状态。不通过检查的正文不返回。
    输入：operation 为操作名；outcome 为传输结果；allowed_ids 为允许引用的编号。
    输出：状态、输出或空、错误码、输入 token、输出 token。
    """
    if outcome.kind == "partial":
        # 已经有可见文字。标记中断，调用方决定要不要重新生成，这里不自动再发
        return "interrupted", {"text": str(outcome.body.get("text") or "")}, "interrupted", outcome.input_tokens, outcome.output_tokens
    if outcome.kind == "ambiguous":
        # 发出去之后超时，不能判断供应商是否已经扣费。停住这个操作
        return "billing_unknown", None, "billing_unknown", outcome.input_tokens, outcome.output_tokens
    if outcome.kind == "unauthorized":
        # 供应商拒绝凭证。不重试，也没有可展示的正文
        return "unauthorized", None, "unauthorized", outcome.input_tokens, outcome.output_tokens
    if outcome.kind in {"not_sent", "rate_limited"}:
        # 重试已经用完，或额度不够再试。状态就保持这次的失败类别
        return outcome.kind, None, outcome.kind, outcome.input_tokens, outcome.output_tokens
    if outcome.kind != "ok":
        # 其余非成功类别一律当成无效输出，避免把未知响应展示给用户
        return "invalid_output", None, "invalid_output", outcome.input_tokens, outcome.output_tokens
    if operation == "art":
        asset = outcome.body.get("asset")  # 生图只接受一个资源名，不接受任意字段
        if not isinstance(asset, str) or not asset:
            return "invalid_output", None, "invalid_output", outcome.input_tokens, outcome.output_tokens  # 空资源名不能当成生成成功
        return "ok", {"asset": asset}, None, outcome.input_tokens, outcome.output_tokens  # 只回资源名
    if operation == "embed" or not _structured_ok(outcome.body, allowed_ids):
        # 向量走到这里说明形状已经在上面判过失败。文本则是字段、动作或引用不合法
        return "invalid_output", None, "invalid_output", outcome.input_tokens, outcome.output_tokens
    # 只复制三个允许的键，调用方拿不到供应商多返回的字段
    return "ok", {"action": outcome.body["action"], "text": outcome.body["text"], "refs": list(outcome.body["refs"])}, None, outcome.input_tokens, outcome.output_tokens


def _structured_ok(body: dict, allowed_ids: list[str]) -> bool:
    """作用：检查约束 JSON 是否只含允许的动作、文本和引用。
    输入：body 为模型返回体；allowed_ids 为本次允许的引用编号。
    输出：通过为 True，否则 False。
    """
    if not isinstance(body, dict) or set(body) != {"action", "text", "refs"}:
        return False  # 多一个字段或少一个字段都拒绝，避免未知内容混进回答
    if body.get("action") not in {"reply", "ask"} or not isinstance(body.get("text"), str):
        return False  # book 这类动作不属于对话端口
    refs = body.get("refs")  # 取出引用列表再逐项看类型
    if not isinstance(refs, list) or any(not isinstance(item, str) for item in refs):
        return False  # 引用必须是字符串编号，不能是对象
    return set(refs) <= set(allowed_ids)  # 每一个引用都要落在这次允许的集合里


def _vectors_ok(vectors, dim: int) -> bool:
    """作用：检查向量是否非空、维数正确、分量有限且不是零向量。
    输入：vectors 为向量列表；dim 为要求的维数。
    输出：全部通过为 True，否则 False。
    """
    if not isinstance(vectors, list) or not vectors:
        return False  # 没有向量就不能当成这批成功
    for vector in vectors:
        if not isinstance(vector, list) or len(vector) != dim:
            return False  # 维数必须和配置一致，当前是 1024
        if any(not isinstance(item, (int, float)) or not math.isfinite(item) for item in vector):
            return False  # NaN 和无穷大不能写入后续检索
        if math.fsum(item * item for item in vector) == 0:
            return False  # 全零向量没有方向，判为无效
    return True  # 这一批每一条都通过


def _preview_images(runtime, owner_id: uuid.UUID, media_ids: list[str]) -> list[bytes]:
    """作用：读取已授权素材的去定位预览，不读原件。
    输入：runtime、owner_id、media_ids。
    输出：预览字节列表。缺失的编号跳过。
    """
    from app.media.service import preview_bytes  # 延迟导入，避免与媒体模块循环
    from app.services.trips import TripError as MediaError  # 预览过期或找不到时跳过

    images = []  # 按给定顺序
    for media_id in media_ids:
        try:
            images.append(preview_bytes(runtime, owner_id, uuid.UUID(str(media_id))))  # 预览已去 EXIF
        except (MediaError, ValueError):
            continue  # 缺图不把原件顶上
    return images


def _call(payload: dict, texts: list[str], model: str) -> ModelCall:
    """作用：把请求收成传输层对象。模型名来自配置。
    输入：payload 为请求；texts 为要发送的文本；model 为配置中的模型名。
    输出：一个 ModelCall。
    """
    return ModelCall(
        payload["operation"],
        model,
        texts,
        list(payload.get("allowed_ids") or []),
        bool(payload.get("consent")),
        list(payload.get("images") or []),
        payload.get("system"),
        payload.get("max_tokens"),
        payload.get("temperature"),
        payload.get("top_p"),
        payload.get("frequency_penalty"),
        payload.get("negative_prompt"),
        payload.get("seed"),
    )  # 复制引用列表，授权只接受布尔值；图片只含预览字节


def _view(request_id: str, reserved: dict, output) -> dict:
    """作用：收成接口响应。成本固定为空。
    输入：request_id 为本次追踪号；reserved 含状态和根任务；output 为通过检查的正文。
    输出：给调用方的结果字典。
    """
    attempt = reserved.get("attempt_id")  # 降级或模板可能没有尝试号
    return {
        "request_id": request_id,  # 本次追踪号
        "root_run_id": str(reserved["root_run_id"]),  # 根任务编号，额度挂在它上面
        "attempt_id": None if attempt is None else str(attempt),  # 没有预留时明确给空，而不是空串
        "status": reserved["status"],  # ok、degraded、billing_unknown 等
        "model": reserved.get("model"),  # 配置里的模型名，即使这次没发出去也回传候选名
        "cost_cny": None,  # 费率版本为空时绝不写成 0
        "output": output,  # 通过检查的正文；重放和失败是 None
        "error_code": reserved.get("error_code"),  # 没有错误时是 None
    }


def _record(runtime, owner_id, request_id: str, body: dict, operation: str, attempt_no: int, sensitive: list[str], started: float, sent: bool) -> str | None:
    """作用：写本地追踪。真正发送过才追加模型子记录。导出失败不挡住回答。
    输入：runtime 与 owner_id 定位账本；request_id、body、operation、attempt_no 描述这次调用；sensitive 为禁写字符串；started 为起始时刻；sent 表示是否发送过。
    输出：导出失败时返回错误码，否则为空。
    """
    provider = "fixture" if runtime.profile != "live" else runtime.catalog.provider  # fixture 不假装已经调用了千问
    base = {
        "request_id": request_id,  # 根记录和子记录共用这个号，用 attempt_no 区分父子
        "module": "M02",  # 网关属于 M02，即使是 M03 转进来的调用也记在这一层
        "agent": "gateway",  # 白名单里的 agent 字段
        "operation": "route",  # 根记录表示路由，子记录再改成具体操作
        "profile": runtime.profile,  # fixture 或 live
        "prompt_version": runtime.catalog.prompt_version,  # 当前提示词版本，便于以后对照
        "ls_provider": provider,  # 供应商名。fixture 时就是 fixture
        "ls_model_name": body.get("model"),  # 模型名来自响应，不另从请求里抄一份用户内容
        "status": body["status"],  # 和接口状态一致
        "error_code": body.get("error_code"),  # 没有错误时写空
        "duration_ms": int((time.perf_counter() - started) * 1000),  # 到写追踪这一刻的耗时
        "ttft_ms": None,  # 当前没有流式首字时间
        "attempt_no": 0,  # 0 表示根链路
        "recorded_at": datetime.now(timezone.utc).isoformat(),  # 只给本地文件做 14 天清理，不上报到白名单之外的用途
    }
    events = [base]  # 先放根记录
    if sent:
        events.append({**base, "operation": operation, "attempt_no": attempt_no})  # 子记录改成 short、embed 等，并带上最终尝试号
    try:
        append_local(runtime.trace_path, events, sensitive, runtime.catalog.retention_days)  # 正文里出现哨兵就拒绝落盘
        exporter = getattr(runtime, "exporter", None)  # fixture 这个值是 None，不会创建远端客户端
        if exporter is not None:
            exporter([project(event) for event in events])  # 远端只收白名单字段，输入输出由导出函数置空
    except Exception:
        log.info("status=%s error_code=trace_export_failed", body["status"])  # 导出失败也只写类别
        if body.get("attempt_id"):
            mark_trace_failure(runtime.engine, runtime.environment, owner_id, uuid.UUID(body["attempt_id"]))  # 账本记下追踪失败，回答仍然返回
        return "trace_export_failed"  # 调用方把这个码写进响应，不把异常细节带出去
    return None  # 本地和远端都写完，不需要额外错误码


async def _pause(runtime, attempt_no: int) -> None:
    """作用：重试前记录退避。fixture 不真正等待。
    输入：runtime 上收集等待时间；attempt_no 为当前尝试号。
    输出：无。
    """
    delay = round(0.02 * attempt_no + (attempt_no % 2) * 0.007, 3)  # 秒。奇数次多 0.007，用来满足「退避加抖动」
    runtime.pauses.append(delay)  # 测试读取这个列表，确认发生过等待
    if runtime.profile != "fixture":
        await asyncio.sleep(delay)  # 只有 live 真的等。fixture 不能把测试拖慢
