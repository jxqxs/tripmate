"""图状态只保留引用。用户原话留在受权限保护的消息表。

LangGraph 在这里只负责把这一轮的编号写进 Postgres 检查点。
恢复对话时先核对线程归属，再读这份状态。
"""
from typing import TypedDict  # 用类型字典限制图里允许出现的键

from langgraph.graph import END, START, StateGraph  # START/END 是图的入口和出口


class CompanionState(TypedDict):
    """检查点允许保存的全部字段。这里没有用户原话、草稿和卡片正文。"""
    trip_id: str  # 关联的旅行。没有旅行时存空串，不存 None，方便检查点序列化
    turn_id: str  # 这一轮的服务端编号，对应 app.turns.id
    intent: str  # 规则识别出的意图：chat、fatigue、quiet、fact、draft、recover
    ref_ids: list[str]  # 这一轮允许引用的事实卡编号。不是正文
    proposal_id: str  # 打开中的提案编号。没有提案时是空串
    revision: int  # 线程修订号。每次成功准备一轮就加一
    budget_used: int  # 这个线程已经完成的轮数。降级的那一轮不加


def build_graph(checkpointer):
    """作用：编译只有一个记忆节点的图。
    输入：checkpointer 为 Postgres 检查点保存器。
    输出：可调用的编译图。
    """
    def remember(state: CompanionState) -> CompanionState:
        """作用：原样返回已裁过的状态，不在节点里生成句子。
        输入：state 为只含编号和意图的图状态。
        输出：同一个状态。
        """
        # 节点只回写白名单字段。即使调用方多传了别的键，也不会进入返回状态
        return {
            "trip_id": state.get("trip_id") or "",  # 缺省当成没有旅行
            "turn_id": state["turn_id"],  # 轮次编号必须有，缺失就让图失败而不是写空状态
            "intent": state["intent"],  # 原样保存规则意图
            "ref_ids": list(state.get("ref_ids") or []),  # 复制一份，避免调用方之后改到检查点里的列表
            "proposal_id": state.get("proposal_id") or "",  # 没有提案就留空串
            "revision": int(state.get("revision") or 0),  # 修订号按整数保存
            "budget_used": int(state.get("budget_used") or 0),  # 预算计数按整数保存
        }

    graph = StateGraph(CompanionState)  # 声明这张图的状态形状
    graph.add_node("remember", remember)  # 唯一节点：把白名单状态写入检查点
    graph.add_edge(START, "remember")  # 进入图就执行 remember，中间不插入模型节点
    graph.add_edge("remember", END)  # 写完即结束。日常闲聊不调用子图
    return graph.compile(checkpointer=checkpointer)  # 绑上 PostgresSaver 后，invoke 会落库


def persist(graph, thread_id: str, state: dict) -> None:
    """作用：按线程号写入检查点。
    输入：graph 为编译图；thread_id 为已鉴权的线程编号；state 为不含原话的状态。
    输出：无。
    """
    # configurable.thread_id 是 LangGraph 区分会话的键。它不是用户可以指定的归属
    graph.invoke(state, {"configurable": {"thread_id": thread_id}})


def read_state(graph, thread_id: str) -> dict:
    """作用：读回该线程最新检查点，并只留下白名单键。
    输入：graph 为编译图；thread_id 为线程编号。
    输出：状态字典。没有检查点时各字段为空。
    """
    snapshot = graph.get_state({"configurable": {"thread_id": thread_id}})  # 没有记录时 values 可能为空
    values = dict(snapshot.values or {})  # 空检查点当成空字典，避免 None 上取下标
    # 按类声明的字段回填。检查点里多出来的内部键不会出现在接口响应中
    return {key: values.get(key) for key in CompanionState.__annotations__}
