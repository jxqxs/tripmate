"""模型传输。fixture 不访问网络；live 只在允许的主机上发送。"""
import hashlib  # 用文本哈希生成固定向量，同一句话每次结果相同
import threading  # 并发验收会同时发送，计数器必须加锁
from dataclasses import dataclass, field  # 传输请求和结果用数据类，避免散落字典键

import httpx  # live 直接用 HTTP 客户端。重试次数保持 0，不交给 SDK 自动重试

from app.core.net import transmit  # 先过主机白名单，再真正发请求


@dataclass
class Outcome:
    """传输层一次尝试的结果。kind 决定网关会不会重试。"""
    kind: str  # ok、not_sent、rate_limited、unauthorized、ambiguous、partial、invalid
    body: dict = field(default_factory=dict)  # 成功时的结构化正文。每次默认新字典，避免共用
    retryable: bool = False  # 只有明确没发出去或 429 才为真
    input_tokens: int | None = None  # 供应商用量。没有就保持空，不当成 0 费用
    output_tokens: int | None = None  # 输出 token。向量调用通常没有这项


@dataclass
class ModelCall:
    """一次准备发送的内容。模型名由网关从配置填入，不由客户端指定。"""
    operation: str  # short、plan、vision、embed、art
    model: str  # ini 里的模型名
    texts: list[str]  # 要发送的文本。向量可以有多条
    allowed_ids: list[str]  # 允许模型引用的编号
    consent: bool  # 看图是否已经授权。传输层只携带，不自行放宽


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

    def __init__(self, base_url: str, api_key: str) -> None:
        """作用：保存千问兼容接口的基址和密钥。
        输入：base_url 为接口根；api_key 为请求头凭证。
        输出：无。
        """
        self.base_url = base_url.rstrip("/")  # 去掉末尾斜杠，后面拼接路径时不会出现双斜杠
        self.api_key = api_key  # 只放在请求头里。不写日志，不放进追踪
        self.calls = 0  # live 探测也可以用它确认只发了一次

    async def send(self, call: ModelCall) -> Outcome:
        """作用：先登记主机，再发 HTTP。连接失败算未发送，读超时算无法判断扣费。
        输入：call 为一次模型调用。
        输出：按状态码和异常类别返回的 Outcome。
        """
        self.calls += 1  # 进入这个方法就计一次，和网关的额度次数对齐
        if call.operation == "embed":
            path = "/embeddings"  # 向量接口。基址本身已经包含 /v1
            payload = {"model": call.model, "input": call.texts, "dimensions": 1024}  # 维度和配置一致
        elif call.operation == "art":
            path = "/images/generations"  # 背景图接口。只有开关打开才会走到这里
            payload = {"model": call.model, "prompt": "浅色纸纹", "n": 1, "size": "1080x1440"}  # 不把用户照片送去生图
        else:
            path = "/chat/completions"  # 短对话、规划和看图说明都走聊天补全
            payload = {
                "model": call.model,  # 用配置里的模型，不接受请求里临时换模型
                "messages": [{"role": "user", "content": call.texts[0]}],  # 只发这一轮要给模型的文本
                "max_tokens": 64,  # 网关探测和短句不需要长输出
            }
        url = self.base_url + path  # 拼成完整地址，例如 .../v1/chat/completions
        transmit(url, "live")  # 主机不在白名单时这里会拒绝，并且不增加外部计数
        try:
            async with httpx.AsyncClient(timeout=20) as client:  # 单次超时 20 秒。客户端自己的重试是 0
                response = await client.post(url, json=payload, headers={"Authorization": f"Bearer {self.api_key}"})  # 密钥只出现在这一头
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
            return Outcome("invalid")  # 其他 4xx/5xx 不把响应体带出这个函数
        data = response.json()  # 只在成功状态码之后解析
        usage = data.get("usage") or {}  # 没有用量块时用空字典，后面取出的是 None
        if call.operation == "embed":
            vectors = [item.get("embedding", []) for item in data.get("data", [])]  # 按返回顺序收集向量
            return Outcome("ok", {"vectors": vectors}, usage.get("prompt_tokens"), usage.get("total_tokens"))  # 向量把总 token 放在输出位
        text = data["choices"][0]["message"]["content"]  # 取第一条补全。不记录整份响应
        return Outcome(
            "ok",  # 聊天成功。网关还会再检查这句是不是带了不该有的数字
            {"action": "reply", "text": text, "refs": []},  # 包成约束 JSON 的三个字段
            input_tokens=usage.get("prompt_tokens"),  # 输入用量，缺失则为空
            output_tokens=usage.get("completion_tokens"),  # 输出用量，缺失则为空
        )


def _vector(text: str) -> list[float]:
    """作用：由文本生成 1024 个固定的非零小数，只用于夹具。
    输入：text 为一条输入文本。
    输出：1024 维浮点列表。
    """
    seed = hashlib.sha256(text.encode()).digest()  # 32 字节种子。相同文本得到相同种子
    # 每一维都落在 (0, 1]，所以范数不可能是 0
    return [((seed[index % len(seed)] + index) % 97 + 1) / 97 for index in range(1024)]
