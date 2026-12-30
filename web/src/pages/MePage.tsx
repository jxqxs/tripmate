import { useEffect, useState } from "react";
import { Shell } from "../components/Chrome";
import { api, readJson } from "../api";
import { services } from "../data/mock";
import { useTrip } from "../state/store";
import type { QuestMode } from "../types";

const stateText = { connected: "已连接", auth_required: "需要授权", unavailable: "暂不可用" };
type Connection = { id: string; provider: string; status: string; resource: string; resource_name?: string; scopes?: string };
const tuniuResources: { resource: "train" | "hotel"; name: string; hint: string }[] = [
  { resource: "train", name: "火车票", hint: "只读查询车次和席别，不代订、不代扣。" },
  { resource: "hotel", name: "酒店", hint: "只读查询酒店和起价，不代订、不代扣。" },
];
const modes: { id: QuestMode; label: string }[] = [
  { id: "natural", label: "自然陪伴" },
  { id: "light", label: "轻度探索" },
  { id: "game", label: "游戏探索" },
];

export function MePage() {
  const trip = useTrip();
  const [editing, setEditing] = useState<string>();
  const [connections, setConnections] = useState<Connection[]>([]);
  const [connectionsLoading, setConnectionsLoading] = useState(false);
  const [connBusy, setConnBusy] = useState("");
  const [connMessage, setConnMessage] = useState("");
  const [oauthPage, setOauthPage] = useState("");

  async function refreshConnections() {
    if (!trip.connected) {
      setConnections([]);
      return;
    }
    setConnectionsLoading(true);
    try {
      const body = await readJson<{ items: Connection[]; oauth_page?: string }>(await api("/api/v1/connections"));
      setConnections(Array.isArray(body.items) ? body.items : []);
      setOauthPage(body.oauth_page || "");
      setConnMessage("");
    } catch {
      setConnMessage("连接状态没有读取到，请稍后再试。");
    } finally {
      setConnectionsLoading(false);
    }
  }

  useEffect(() => {
    void refreshConnections();
    const onFocus = () => void refreshConnections();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trip.connected, trip.page]);

  async function connectResource(resource: "train" | "hotel") {
    if (oauthPage) {
      try {
        const target = new URL(oauthPage);
        if (target.origin !== window.location.origin) {
          window.open(oauthPage, "_blank", "noopener");
          setConnMessage(`授权回调在 ${target.origin}，请在新打开的页面登录同一账号并点「授权${resource === "train" ? "火车查询" : "酒店查询"}」。`);
          return;
        }
      } catch {
        // 地址解析失败时仍按当前页面发起授权
      }
    }
    setConnBusy(resource);
    setConnMessage("");
    try {
      const body = await readJson<{ status?: string; authorization_url?: string; warnings?: string[] }>(
        await api("/api/v1/oauth/tuniu/start", {
          method: "POST",
          body: JSON.stringify({ resource }),
        }),
      );
      if (body.authorization_url) {
        window.location.assign(body.authorization_url);
        return;
      }
      setConnMessage(body.status === "not_connected" ? "途牛连接当前未启用。" : "没有拿到授权地址，请稍后再试。");
    } catch (error) {
      const code = error instanceof Error ? error.message : "";
      if (code === "AUTH_REQUIRED") {
        setConnMessage("请先登录后再连接。");
      } else if (code === "REGISTRATION_FAILED" || code === "REGISTRATION_BUSY") {
        setConnMessage("途牛连接服务刚才是临时失败，请再点一次「连接」。");
      } else if (code === "OAUTH_CONFIG") {
        setConnMessage("服务端缺少途牛回调地址或保管密钥，暂时无法发起授权。");
      } else {
        setConnMessage(`发起授权没有成功（${code || "未知错误"}），请稍后再试。`);
      }
    } finally {
      setConnBusy("");
    }
  }

  async function disconnectResource(connectionId: string, resource: string) {
    setConnBusy(resource);
    setConnMessage("");
    try {
      await readJson(await api(`/api/v1/connections/${connectionId}`, { method: "DELETE" }));
      await refreshConnections();
    } catch {
      setConnMessage("断开连接没有成功，请稍后再试。");
    } finally {
      setConnBusy("");
    }
  }

  function connectionOf(resource: "train" | "hotel") {
    return connections.find((item) => {
      const name = item.resource_name || (item.resource?.endsWith("/train") ? "train" : item.resource?.endsWith("/hotel") ? "hotel" : item.resource);
      return name === resource && item.status === "connected";
    });
  }
  const toggles = [
    ["locationOn", "定位", trip.locationOn],
    ["visionOn", "云端看图", trip.visionOn],
    ["memoryOn", "个人记忆", trip.memoryOn],
    ["nudgeOn", "主动提醒", trip.nudgeOn],
  ] as const;
  return (
    <Shell>
      <div className="heading">
        <div>
          <h1>我的</h1>
          <p>现在的搭子是{trip.persona === "gentle" ? "温柔搭子" : "元气搭子"}。切换不会改行程事实。</p>
        </div>
      </div>
      <section className="panel" style={{ padding: 20 }}>
        <h2>探索方式</h2>
        <p className="guide">伴侣负责对话，奇遇任务可以跳过。游戏探索额外展示成就和收集进度。</p>
        <div className="vertical">
          {modes.map((item) => (
            <button key={item.id} type="button" className={trip.questMode === item.id ? "soft" : "ghost"} onClick={() => trip.setQuestMode(item.id)}>
              {item.label}
              {trip.questMode === item.id ? " · 当前" : ""}
            </button>
          ))}
        </div>
      </section>
      <section style={{ marginTop: 22 }}>
        <h2>偏好</h2>
        <div className="vertical">
          {trip.preferences.map((item) => (
            <article key={item.id} className="panel" style={{ padding: 16 }}>
              {editing === item.id ? (
                <input value={item.label} aria-label="修改偏好" onChange={(event) => trip.updatePreference(item.id, event.target.value)} />
              ) : (
                <p>{item.label}</p>
              )}
              <p className="guide">
                {item.temporary ? "临时状态" : "长期喜好"} · 来源：{item.source}
              </p>
              <div className="actions">
                <button type="button" className="ghost mini" onClick={() => setEditing(editing === item.id ? undefined : item.id)}>
                  修改
                </button>
                <button type="button" className="ghost mini" onClick={() => trip.removePreference(item.id)}>
                  删除
                </button>
              </div>
            </article>
          ))}
          {trip.surfaceState === "loading" && <p className="guide">正在载入</p>}
          {trip.surfaceState === "error" && <p className="warn">偏好没有载入。</p>}
          {trip.surfaceState !== "loading" && !trip.preferences.length && <p className="blank panel">还没有留下偏好。</p>}
        </div>
      </section>
      <section style={{ marginTop: 22 }}>
        <h2>已保存的记忆</h2>
        <div className="vertical">
          {trip.memories.map((item) => (
            <article key={item.id} className="panel" style={{ padding: 16 }}>
              <p>{item.text}</p>
              <p className="guide">{item.source}</p>
              <button type="button" className="ghost mini" onClick={() => trip.removeMemory(item.id)}>
                删除
              </button>
            </article>
          ))}
          {trip.surfaceState === "loading" && <p className="guide">正在载入记忆</p>}
          {trip.surfaceState === "error" && <p className="warn">记忆没有载入。</p>}
          {trip.surfaceState !== "loading" && !trip.memories.length && <p className="blank panel">记忆是空的。找不到时我会直接说。</p>}
        </div>
      </section>
      <section style={{ marginTop: 22 }}>
        <h2>旅行记录</h2>
        <button type="button" className="trip wide" onClick={() => trip.setPage("records")}>
          <span>
            <b>查看全部旅行</b>
            <small>按旅行回看足迹、奇遇与留下的原话。</small>
          </span>
        </button>
      </section>
      <section className="vertical" style={{ marginTop: 22 }}>
        <h2>授权</h2>
        {toggles.map(([key, label, value]) => (
          <label key={key} className="panel split" style={{ padding: "12px 16px" }}>
            <span>
              {label}
              <span className="guide" style={{ display: "block" }}>
                默认关闭，由你打开
              </span>
            </span>
            <input type="checkbox" checked={value} onChange={(event) => trip.setToggle(key, event.target.checked)} />
          </label>
        ))}
      </section>
      {trip.notice && (
        <section className="panel" style={{ marginTop: 22, padding: 16 }}>
          <h2>使用与隐私告知</h2>
          <p>地图：{trip.notice.map.display}</p>
          <p>字体：{trip.notice.fonts.cjk_ready ? "导出中文字体已就绪" : "导出缺中文字体，会标 FONT_MISSING"}。</p>
          <p>隐私：{trip.notice.privacy.logs}</p>
          <p>清理：{trip.notice.privacy.delete}</p>
        </section>
      )}
      {trip.connected && (
        <section style={{ marginTop: 22 }}>
          <button type="button" className="ghost" onClick={() => void trip.signOut()}>
            退出登录
          </button>
        </section>
      )}
      <section style={{ marginTop: 22 }}>
        <h2>服务连接</h2>
        {oauthPage && (
          <p className="guide">
            如果是在本机地址打开页面，授权回调收不到这里的登录会话，请改为打开
            {" "}
            <a href={oauthPage} target="_blank" rel="noreferrer">
              途牛连接页
            </a>
            ，在同一处登录同一个账号后再点授权。
          </p>
        )}
        {connMessage && <p className="guide warn">{connMessage}</p>}
        <div className="vertical">
          {services
            .filter((item) => item.id !== "train" && item.id !== "hotel")
            .map((item) => (
              <article key={item.id} className="panel split" style={{ padding: "12px 16px" }}>
                <span>{item.name}</span>
                <span className="chip">{stateText[item.state]}</span>
              </article>
            ))}
          {tuniuResources.map((item) => {
            const linked = connectionOf(item.resource);
            return (
              <article key={item.resource} className="panel split" style={{ padding: "12px 16px" }}>
                <span style={{ flex: 1 }}>
                  {item.name}
                  <span className="guide" style={{ display: "block" }}>
                    {item.hint}
                  </span>
                </span>
                <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span className="chip">{linked ? stateText.connected : "未连接"}</span>
                  {linked ? (
                    <button
                      type="button"
                      className="ghost mini"
                      disabled={connBusy === item.resource}
                      onClick={() => void disconnectResource(linked.id, item.resource)}
                    >
                      {connBusy === item.resource ? "处理中" : "断开"}
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="soft mini"
                      disabled={!trip.connected || connBusy === item.resource}
                      onClick={() => void connectResource(item.resource)}
                    >
                      {connBusy === item.resource ? "处理中" : "连接"}
                    </button>
                  )}
                </span>
              </article>
            );
          })}
          {!trip.connected && <p className="guide">登录后才能连接途牛火车和酒店查询。</p>}
          {connectionsLoading && <p className="guide">正在读取连接状态</p>}
          {connMessage && <p className="warn">{connMessage}</p>}
          <p className="guide">
            连接会跳到途牛授权页，同意后回到本站；也可以打开 <a href="/oauth/tuniu">/oauth/tuniu</a> 连接页查看状态。
          </p>
        </div>
      </section>
    </Shell>
  );
}
