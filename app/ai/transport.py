"""模型传输。fixture 不访问网络；live 只在允许的主机上发送。"""
import hashlib  # 用文本哈希生成固定向量，同一句话每次结果相同
import json  # 随行记录夹具把判断收成 JSON
import logging  # 生图失败只记状态码，不记提示词和响应体
import random  # 夹具视觉提示词需要固定配方
import threading  # 并发验收会同时发送，计数器必须加锁
import uuid  # 生图文件名
from dataclasses import dataclass, field  # 传输请求和结果用数据类，避免散落字典键
from pathlib import Path  # 背景图只写私有目录

log = logging.getLogger("tripmate.transport")  # 固定名字，方便和网关日志对照

import httpx  # live 直接用 HTTP 客户端。重试次数保持 0，不交给 SDK 自动重试

from app.core.net import transmit  # 先过主机白名单，再真正发请求


def _three_literary(original: str) -> str:
    """作用：夹具润色也给出三个 20–100 字候选。
    输入：original。
    输出：编号后的三段正文。
    """
    core = " ".join((original or "").split()).strip().rstrip("。！？!?…") or "先把这一页记下"
    chunks = [part.strip() for part in core.replace("、", "，").split("，") if part.strip()]
    if len(chunks) >= 2:
        poem = "\n".join(chunks) + "\n风还在。这一页先轻轻记下。"
        prose = f"{chunks[-1]}。{'，'.join(chunks[:-1])}。把这一页轻轻写下。"
        quiet = f"{chunks[0]}。其余不必说尽，风还在这一页。"
    else:
        poem = f"{core}\n风还在\n这一页先轻轻记下。"
        prose = f"{core}。把这一页轻轻写下，像随手夹进一本旧书。"
        quiet = f"{core}。其余的，先不必说尽。"
    fillers = ("风还在，先轻轻记下。", "把这一页就这样留下。", "其余的，先不必说尽。")

    def _fit(text: str, extra: str) -> str:
        body = text.strip()
        compact = "".join(body.split())
        if len(compact) < 20:
            body = (body.rstrip("。") + "。" if body else "") + extra
        compact = "".join(body.split())
        if len(compact) > 100:
            kept: list[str] = []
            n = 0
            for ch in body:
                if ch.isspace():
                    kept.append(ch)
                    continue
                if n >= 100:
                    break
                kept.append(ch)
                n += 1
            body = "".join(kept).strip()
        return body

    one = _fit(poem, fillers[0])
    two = _fit(prose, fillers[1])
    three = _fit(quiet, fillers[2])
    return f"1.\n{one}\n\n2.\n{two}\n\n3.\n{three}"


@dataclass
class Outcome:
    """传输层一次尝试的结果。kind 决定网关会不会重试。"""
    kind: str  # ok、not_sent、rate_limited、unauthorized、ambiguous、partial、invalid
    body: dict = field(default_factory=dict)  # 成功时的结构化正文。每次默认新字典，避免共用
    retryable: bool = False  # 只有明确没发出去或 429 才为真
    input_tokens: int | None = None  # 供应商用量。没有就保持空，不当成 0 费用
    output_tokens: int | None = None  # 输出 token。向量调用通常没有这项
    choice_count: int | None = None  # 候选项数量。只给模型诊断用，不进入对话正文三字段


@dataclass
class ModelCall:
    """一次准备发送的内容。模型名由网关从配置填入，不由客户端指定。"""
    operation: str  # short、plan、vision、embed、art
    model: str  # ini 里的模型名
    texts: list[str]  # 要发送的文本。向量可以有多条
    allowed_ids: list[str]  # 允许模型引用的编号
    consent: bool  # 看图是否已经授权。传输层只携带，不自行放宽
    images: list[bytes] = field(default_factory=list)  # 已去定位的预览字节。不发送原件
    system: str | None = None  # 可选系统提示。手账润色才带
    max_tokens: int | None = None  # 空则按操作默认
    temperature: float | None = None
    top_p: float | None = None
    frequency_penalty: float | None = None
    negative_prompt: str | None = None  # 生图反向提示
    seed: int | None = None  # 生图种子，空则由供应商决定


class FixtureTransport:
    """确定性响应。副作用：不增加外部请求计数。"""

    def __init__(self) -> None:
        """作用：准备夹具传输的发送计数。
        输入：无。
        输出：无。实例上有 calls 和 lock。
        """
        self.calls = 0  # 测试用这个数确认实际进入了传输层几次
        self.lock = threading.Lock()  # 两个并发请求同时加一也不会丢计数

    async def send(self, call: ModelCall) -> Outcome:
        """作用：按操作返回固定内容，不访问网络。
        输入：call 为一次模型调用。
        输出：成功的 Outcome。向量、生图、看图和对话各有固定正文。
        """
        with self.lock:
            self.calls += 1  # 先计数，后面无论哪条分支都算一次发送
        if call.operation == "embed":
            # 每条文本一个 1024 维向量。顺序和输入一致
            return Outcome("ok", {"vectors": [_vector(text) for text in call.texts]}, input_tokens=8, output_tokens=0)
        if call.operation == "art":
            # fixture 背景是固定资源名。即使配置里打开了生图，这里也不访问云端
            return Outcome("ok", {"asset": "fixture-background"}, input_tokens=0, output_tokens=0)
        if call.operation == "vision":
            # 看图的固定描述。不回传图片本身
            return Outcome("ok", {"action": "reply", "text": "画面里有水面。", "refs": []}, input_tokens=12, output_tokens=4)
        blob = "\n".join(call.texts)
        if call.system and "手账艺术家" in call.system:
            from app.journal.visual import fallback_prompt, pick_recipe

            original = blob.rsplit("【手账正文】", 1)[-1].split("【", 1)[0].strip() if "【手账正文】" in blob else blob.strip()
            recipe = pick_recipe(original, "随心生成", rng=random.Random(7))
            return Outcome("ok", {"action": "reply", "text": fallback_prompt(original, recipe), "refs": []}, input_tokens=24, output_tokens=80)
        if call.system and "journal_record" in call.system and "TripMate 聊天助手" in call.system:
            from app.journal.loop import fixture_reply

            payload = fixture_reply(blob)
            return Outcome("ok", {"action": "reply", "text": json.dumps(payload, ensure_ascii=False), "refs": []}, input_tokens=16, output_tokens=12)
        if call.system and "随行记录" in call.system:
            from app.journal.capture import local_capture

            spoken = blob.rsplit("【本轮】", 1)[-1].strip() if "【本轮】" in blob else blob.strip()
            quotes = local_capture(spoken)
            payload = {"record": bool(quotes), "quotes": quotes}
            return Outcome("ok", {"action": "reply", "text": json.dumps(payload, ensure_ascii=False), "refs": []}, input_tokens=12, output_tokens=8)
        if (call.system and "旅行文学" in call.system) or ("原句：" in blob and "只输出润色后的一两句" in blob):
            original = blob.rsplit("原句：", 1)[-1].strip() if "原句：" in blob else blob.strip()
            return Outcome("ok", {"action": "reply", "text": _three_literary(original), "refs": []}, input_tokens=12, output_tokens=8)
        # 短对话和规划共用这句。它不含数字，方便事实检查把它当成安全草稿
        return Outcome("ok", {"action": "reply", "text": "我在。", "refs": []}, input_tokens=12, output_tokens=4)


class ScriptedTransport:
    """按队列返回预设结果，供失败注入。"""

    def __init__(self, outcomes: list[Outcome]) -> None:
        """作用：复制一份预设结果队列，供失败注入。
        输入：outcomes 为按顺序弹出的结果。
        输出：无。
        """
        self.outcomes = list(outcomes)  # 复制一份，避免测试在外面继续改同一个列表
        self.calls = 0  # 每弹出一个结果加一，包括队列空了之后的兜底
        self.lock = threading.Lock()  # 并发测试共用一个脚本传输时不会抢同一项

    async def send(self, call: ModelCall) -> Outcome:
        """作用：弹出队列中的下一个结果。队列空时返回固定安全回复。
        输入：call 为一次模型调用，此处不读取其正文。
        输出：一个 Outcome。
        """
        with self.lock:
            self.calls += 1  # 无论是否还有预设，都算进入了传输层
            if not self.outcomes:
                return Outcome("ok", {"action": "reply", "text": "我在。", "refs": []}, input_tokens=1, output_tokens=1)  # 兜底，字段齐全
            return self.outcomes.pop(0)  # 按测试排好的顺序取出下一种失败或成功


class LiveTransport:
    """千问兼容接口。前置条件：profile 为 live，且基址已通过主机检查。"""

    def __init__(self, base_url: str, api_key: str, asset_dir=None) -> None:
        """作用：保存千问兼容接口的基址、密钥和可选生图目录。
        输入：base_url 为接口根；api_key 为请求头凭证；asset_dir 为背景图落盘目录。
        输出：无。
        """
        self.base_url = base_url.rstrip("/")  # 去掉末尾斜杠，后面拼接路径时不会出现双斜杠
        self.api_key = api_key  # 只放在请求头里。不写日志，不放进追踪
        self.asset_dir = Path(asset_dir) if asset_dir else None  # live 生图才需要
        self.calls = 0  # live 探测也可以用它确认只发了一次
        self.vision_images = 0  # 实际上送的预览张数，不含原件
        self.art_saved = None  # 最近一张背景的文件名，不含字节

    async def send(self, call: ModelCall) -> Outcome:
        """作用：先登记主机，再发 HTTP。连接失败算未发送，读超时算无法判断扣费。
        输入：call 为一次模型调用。
        输出：按状态码和异常类别返回的 Outcome。
        """
        self.calls += 1  # 进入这个方法就计一次，和网关的额度次数对齐
        timeout = 20.0  # 短对话默认
        if call.operation == "embed":
            path = "/embeddings"  # 向量接口。基址本身已经包含 /v1
            payload = {"model": call.model, "input": call.texts, "dimensions": 1024}  # 维度和配置一致
        elif call.operation == "art":
            path = "/images/generations"  # 背景图接口。只有开关打开才会走到这里
            payload = {
                "model": call.model,
                "prompt": (call.texts[0] if call.texts else "浅色纸纹") or "浅色纸纹",
                "n": 1,
                "size": "1080x1440",
                "response_format": "b64_json",
            }  # 不把用户照片送去生图
            if call.negative_prompt:
                payload["negative_prompt"] = call.negative_prompt
            if call.seed is not None:
                payload["seed"] = call.seed
            timeout = 90.0  # 与配置里的生图超时对齐
        elif call.operation == "vision":
            path = "/chat/completions"
            content = [{"type": "text", "text": call.texts[0] if call.texts else ""}]  # 先放说明
            if call.consent:
                import base64  # 预览转 data URL，不写进日志

                for blob in call.images:
                    encoded = base64.b64encode(blob).decode()  # 只在出站 JSON 里出现
                    content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}})
                self.vision_images = len(call.images)  # 张数可核，字节不外送
            payload = {
                "model": call.model,
                "messages": [{"role": "user", "content": content}],
                "max_tokens": 256,  # 看图只要短描述
            }
            timeout = 40.0  # 与配置里的看图超时对齐
        else:
            path = "/chat/completions"  # 短对话和规划走聊天补全
            messages = []
            if call.system:
                messages.append({"role": "system", "content": call.system})
            messages.append({"role": "user", "content": call.texts[0] if call.texts else ""})
            payload = {
                "model": call.model,  # 用配置里的模型，不接受请求里临时换模型
                "messages": messages,
                "max_tokens": int(call.max_tokens or 64),
            }
            if call.temperature is not None:
                payload["temperature"] = call.temperature
            if call.top_p is not None:
                payload["top_p"] = call.top_p
            if call.frequency_penalty is not None:
                payload["frequency_penalty"] = call.frequency_penalty
            if (call.max_tokens or 0) >= 500:
                timeout = 45.0
        url = self.base_url + path  # 拼成完整地址，例如 .../v1/chat/completions
        transmit(url, "live")  # 主机不在白名单时这里会拒绝，并且不增加外部计数
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:  # 客户端自己的重试是 0
                response = await client.post(url, json=payload, headers={"Authorization": f"Bearer {self.api_key}"})  # 密钥只出现在这一头
                if call.operation == "art" and response.status_code in {400, 422}:
                    response = await _retry_art(client, url, payload, self.api_key, response)
        except httpx.ConnectError:
            return Outcome("not_sent", retryable=True)  # 还没连上，可以重试
        except httpx.ConnectTimeout:
            return Outcome("not_sent", retryable=True)  # 连接超时同样视为未发送
        except httpx.ReadTimeout:
            return Outcome("ambiguous")  # 请求可能已经到达。不能自动再发
        if response.status_code in {401, 403}:
            return Outcome("unauthorized")  # 凭证被拒绝。重试不会改变结果
        if response.status_code == 429:
            return Outcome("rate_limited", retryable=True)  # 限流。网关最多再试一次
        if response.status_code >= 400:
            if call.operation == "art":
                log.info("art_http=%s", response.status_code)  # 只记状态，方便判断规格被拒
            return Outcome("invalid")  # 其他 4xx/5xx 不把响应体带出这个函数
        data = response.json()  # 只在成功状态码之后解析
        usage = data.get("usage") or {}  # 没有用量块时用空字典，后面取出的是 None
        if call.operation == "embed":
            vectors = [item.get("embedding", []) for item in data.get("data", [])]  # 按返回顺序收集向量
            return Outcome("ok", {"vectors": vectors}, usage.get("prompt_tokens"), usage.get("total_tokens"))  # 向量把总 token 放在输出位
        if call.operation == "art":
            asset = await _save_art_response(self.asset_dir, data)  # 兼容 b64 或结果地址
            if not asset:
                log.info("art_http=%s empty", response.status_code)
                return Outcome("invalid")  # 没有图不当成成功
            self.art_saved = asset  # 只记文件名
            return Outcome("ok", {"asset": asset}, usage.get("prompt_tokens"), usage.get("completion_tokens") or usage.get("total_tokens"))
        choices = data.get("choices") or []  # 只取第一条补全，同时记下 choice 数量
        text = choices[0]["message"]["content"]  # 不记录整份响应
        return Outcome(
            "ok",  # 聊天成功。网关还会再检查这句是不是带了不该有的数字
            {"action": "reply", "text": text, "refs": []},  # 只包成网关允许的三个字段
            input_tokens=usage.get("prompt_tokens"),  # 输入用量，缺失则为空
            output_tokens=usage.get("completion_tokens"),  # 输出用量，缺失则为空
            choice_count=len(choices),  # 诊断字段放在 Outcome 上，不混进正文结构
        )


async def _retry_art(client, url: str, payload: dict, api_key: str, response):
    """作用：规格或额外字段被拒时换一种兼容请求，不改 ini。
    输入：已打开的客户端、地址、原请求体、密钥、首次响应。
    输出：最后一次响应。
    """
    headers = {"Authorization": f"Bearer {api_key}"}
    slim = {key: value for key, value in payload.items() if key not in {"negative_prompt", "seed"}}
    attempts = [slim]
    for size in ("1140x1472", "1140*1472", "768x1024", "1024x1024"):
        next_payload = dict(slim)
        next_payload["size"] = size
        attempts.append(next_payload)
    current = response
    for body in attempts:
        current = await client.post(url, json=body, headers=headers)
        if current.status_code < 400:
            return current
        if current.status_code not in {400, 422}:
            return current
    return current


async def _save_art_response(asset_dir: Path | None, data: dict) -> str | None:
    """作用：从兼容接口或结果地址取出第一张图并落盘。
    输入：asset_dir 为私有目录；data 为成功响应 JSON。
    输出：文件名。失败时为空。
    """
    b64, image_url = _art_parts(data)
    if b64:
        return _write_art(asset_dir, b64)
    if image_url and image_url.startswith("data:image") and "," in image_url:
        return _write_art(asset_dir, image_url.split(",", 1)[1])
    if image_url:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                fetched = await client.get(image_url)
        except httpx.HTTPError:
            return None
        if fetched.status_code >= 400 or not fetched.content:
            return None
        return _write_art_bytes(asset_dir, fetched.content)
    return None


def _art_parts(data: dict) -> tuple[str | None, str | None]:
    """作用：找出第一张图的 base64 或地址。
    输入：供应商 JSON。
    输出：(b64, url)。
    """
    rows = data.get("data")
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return rows[0].get("b64_json"), rows[0].get("url")
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    results = output.get("results") or output.get("choices") or []
    if isinstance(results, list) and results and isinstance(results[0], dict):
        row = results[0]
        if row.get("url") or row.get("b64_json"):
            return row.get("b64_json"), row.get("url")
        message = row.get("message") if isinstance(row.get("message"), dict) else {}
        content = message.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict):
            image = content[0].get("image") or content[0].get("url")
            if isinstance(image, str) and image.startswith("data:image") and "," in image:
                return image.split(",", 1)[1], None
            if isinstance(image, str):
                return None, image
        if isinstance(content, str):
            return None, content
    return None, None


def _write_art_bytes(asset_dir: Path | None, raw: bytes) -> str | None:
    """作用：把生图像素写入私有目录。
    输入：asset_dir、原始字节。
    输出：文件名。
    """
    if not asset_dir or not raw:
        return None
    asset_dir.mkdir(parents=True, exist_ok=True)
    name = "art-" + uuid.uuid4().hex + ".png"  # 不使用用户内容当文件名
    (asset_dir / name).write_bytes(raw)  # 只写私有目录
    return name


def _write_art(asset_dir: Path | None, b64: str) -> str | None:
    """作用：把生图结果写成 PNG，不把 base64 带回调用栈以外。
    输入：asset_dir 为私有目录；b64 为供应商返回的图。
    输出：文件名。失败时为空。
    """
    if not asset_dir or not b64:
        return None  # 没有落盘位置就不当成成功
    import base64  # 只在这里解码

    try:
        raw = base64.b64decode(b64)  # 二进制
    except (ValueError, TypeError):
        return None
    return _write_art_bytes(asset_dir, raw)


def _vector(text: str) -> list[float]:
    """作用：由文本生成 1024 个固定的非零小数，只用于夹具。
    输入：text 为一条输入文本。
    输出：1024 维浮点列表。
    """
    seed = hashlib.sha256(text.encode()).digest()  # 32 字节种子。相同文本得到相同种子
    # 每一维都落在 (0, 1]，所以范数不可能是 0
    return [((seed[index % len(seed)] + index) % 97 + 1) / 97 for index in range(1024)]
