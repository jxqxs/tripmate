import { useEffect, useRef, useState } from "react";
import { Modal } from "./Modal";
import { useTrip } from "../state/store";
import type { ChatMessage } from "../types";

function tripMeta(item: { dates?: string; city?: string; createdAt?: string }) {
  const pieces = [item.dates && item.dates !== "日期待定" ? item.dates : "", item.city && item.city !== "未选择" ? item.city : ""].filter(Boolean);
  if (pieces.length) return pieces.join(" · ");
  if (item.createdAt) return `创建于 ${item.createdAt.slice(0, 10)}`;
  return "日期待定";
}

export function ChatHistoryModal({ onClose }: { onClose: () => void }) {
  const trip = useTrip();
  const [selected, setSelected] = useState(trip.currentTripId || "");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [threadId, setThreadId] = useState("");
  const [hasMore, setHasMore] = useState(false);
  const [oldestSeq, setOldestSeq] = useState<number | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setMessages([]);
    setThreadId("");
    setHasMore(false);
    setOldestSeq(undefined);
    void (async () => {
      try {
        const body = await trip.fetchTripHistory(selected || null, undefined, undefined, 50);
        if (!alive) return;
        setMessages(body.messages);
        setThreadId(body.thread_id);
        setHasMore(body.has_more);
        setOldestSeq(body.oldest_seq);
      } catch {
        if (!alive) return;
        if (selected === trip.currentTripId) setMessages(trip.messages);
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [selected, trip.currentTripId]);

  async function loadOlder() {
    if (loadingOlder || !hasMore || oldestSeq === undefined) return;
    setLoadingOlder(true);
    const node = listRef.current;
    const previousHeight = node?.scrollHeight || 0;
    try {
      const body = await trip.fetchTripHistory(selected || null, threadId || undefined, oldestSeq, 50);
      setMessages((list) => {
        const seen = new Set(list.map((item) => item.id));
        return [...body.messages.filter((item) => !seen.has(item.id)), ...list];
      });
      setHasMore(body.has_more);
      setOldestSeq(body.oldest_seq);
      requestAnimationFrame(() => {
        if (node) node.scrollTop = node.scrollHeight - previousHeight;
      });
    } catch {
      /* 保持当前记录 */
    } finally {
      setLoadingOlder(false);
    }
  }

  const others = trip.trips.filter((item) => item.id !== trip.currentTripId);

  return (
    <Modal title="聊天记录与过往旅行" onClose={onClose}>
      <section>
        <h3>按旅行查看对话</h3>
        <p className="guide">每趟旅行固定一条对话；切换旅行就是切换对话，点一趟即可翻看并继续聊。</p>
        <div className="vertical">
          <button
            type="button"
            className={selected === (trip.currentTripId || "") ? "soft" : "ghost"}
            onClick={() => setSelected(trip.currentTripId || "")}
          >
            {trip.currentTripId ? `当前旅行：${trip.tripTitle || "未命名旅行"}` : "新建旅行对话（未保存）"}
          </button>
          {others.map((item) => (
            <button key={item.id} type="button" className={selected === item.id ? "soft" : "ghost"} onClick={() => setSelected(item.id)}>
              {item.title}　{tripMeta(item)}
            </button>
          ))}
        </div>
        <div ref={listRef} style={{ marginTop: 10, maxHeight: 320, overflowY: "auto", paddingRight: 4 }}>
          {loading && <p className="guide">正在读取聊天记录</p>}
          {!loading && hasMore && (
            <p style={{ textAlign: "center" }}>
              <button type="button" className="ghost mini" disabled={loadingOlder} onClick={() => void loadOlder()}>
                {loadingOlder ? "正在读取" : "加载更早的消息"}
              </button>
            </p>
          )}
          {!loading && messages.length > 0 && threadId && (
            <p style={{ textAlign: "center" }}>
              <button
                type="button"
                className="link"
                onClick={() => {
                  void trip.openThread(threadId, selected || undefined).then(onClose);
                }}
              >
                打开这条对话继续聊
              </button>
            </p>
          )}
          {!loading && !messages.length && <p className="guide">这趟还没有聊天记录。</p>}
          {!loading &&
            messages.map((message) => (
              <p key={message.id} className={message.role === "user" ? "paper" : ""}>
                <small className="guide">{message.role === "user" ? "你" : "搭子"}</small>
                <span style={{ display: "block", whiteSpace: "pre-wrap" }}>{message.text}</span>
              </p>
            ))}
        </div>
      </section>
      <section style={{ marginTop: 18 }}>
        <h3>过往旅行</h3>
        <p className="guide">共 {trip.trips.length} 趟。点一趟可以查看它的概要和行程。</p>
        <div className="vertical">
          {trip.trips.map((item) => (
            <button
              key={item.id}
              type="button"
              className="trip wide"
              onClick={() => {
                trip.openTrip(item.id);
                onClose();
              }}
            >
              <span>
                <b>{item.title}</b>
                <small>{tripMeta(item)}</small>
              </span>
            </button>
          ))}
          {!trip.trips.length && <p className="guide">还没有保存的行程。</p>}
          <button
            type="button"
            className="ghost"
            onClick={() => {
              trip.setPage("records");
              onClose();
            }}
          >
            查看全部旅行记录
          </button>
        </div>
      </section>
    </Modal>
  );
}
