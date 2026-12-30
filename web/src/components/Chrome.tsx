import { useEffect, useState, type ReactNode } from "react";
import { PlanDrawer } from "./PlanDrawer";
import { Modal } from "./Modal";
import { Icon } from "./icons";
import { useTrip } from "../state/store";
import type { PageId } from "../types";

export { Modal } from "./Modal";

const functions: { id: PageId; label: string; icon: string }[] = [
  { id: "companion", label: "伴侣", icon: "chat" },
  { id: "quest", label: "奇遇", icon: "trophy" },
  { id: "records", label: "记录", icon: "archive" },
  { id: "journal", label: "手账", icon: "book" },
];

export function DemoTag() {
  const trip = useTrip();
  return <span className="chip">{trip.connected ? "受邀试用" : "演示"}</span>;
}

function tripSubtitle(item: { dates?: string; city?: string; createdAt?: string }) {
  const pieces = [
    item.dates && item.dates !== "日期待定" ? item.dates : "",
    item.city && item.city !== "未选择" ? item.city : "",
  ].filter(Boolean);
  if (pieces.length) return pieces.join(" · ");
  if (item.createdAt) return item.createdAt.slice(0, 10);
  return "日期待定";
}

export function Shell({ children, fixed = false }: { children: ReactNode; summary?: boolean; tripBar?: boolean; aside?: ReactNode; fixed?: boolean }) {
  const trip = useTrip();
  const live = trip.page === "companion" || trip.page === "journal" || fixed;
  const [sideOpen, setSideOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; title: string } | null>(null);
  const orderedTrips = [...trip.trips].sort((left, right) =>
    String(right.createdAt || "").localeCompare(String(left.createdAt || "")),
  );

  useEffect(() => {
    setSideOpen(false);
  }, [trip.viewingId, trip.page, trip.newTripMode]);

  function goPage(id: PageId) {
    trip.setPage(id);
    setSideOpen(false);
  }

  function openTripChat(id: string) {
    trip.openTripChat(id);
    setSideOpen(false);
  }

  return (
    <div className="ds-shell">
      <aside className={`ds-side${sideOpen ? " open" : ""}`} aria-label="旅行导航">
        <div className="ds-sidehead">
          <button type="button" className="brand" aria-label="TripMate 伴侣" onClick={() => goPage("companion")}>
            <span className="brandmark">
              <Icon name="compass" />
            </span>
            TripMate
          </button>
          <button type="button" className="ico ds-sideclose" aria-label="收起导航" onClick={() => setSideOpen(false)}>
            <Icon name="close" />
          </button>
        </div>
        <button type="button" className="primary ds-newbtn" onClick={() => trip.startNewTrip()}>
          <Icon name="route" /> 新建旅行
        </button>
        <nav className="ds-nav" aria-label="主导航">
          {functions.map((item) => (
            <button key={item.id} type="button" className={trip.page === item.id ? "live" : ""} onClick={() => goPage(item.id)}>
              <Icon name={item.icon} />
              {item.label}
            </button>
          ))}
        </nav>
        <p className="ds-sectitle">旅行对话 · 按时间</p>
        <div className="ds-trips" role="list">
          {trip.newTripMode && (
            <button type="button" className="ds-trip new active" disabled>
              <b>新旅行（规划中）</b>
              <small>正在对话里整理草案</small>
            </button>
          )}
          {orderedTrips.map((item) => (
            <div key={item.id} className="ds-triprow" role="listitem">
              <button
                type="button"
                className={`ds-trip${item.id === trip.viewingId ? " active" : ""}`}
                onClick={() => openTripChat(item.id)}
                title={item.title}
              >
                <b>{item.title}</b>
                <small>{tripSubtitle(item)}</small>
              </button>
              <button
                type="button"
                className="ds-tripdel"
                aria-label={`删除 ${item.title}`}
                title="删除这趟旅行"
                onClick={() => setDeleteTarget({ id: item.id, title: item.title })}
              >
                <Icon name="close" />
              </button>
            </div>
          ))}
          {!orderedTrips.length && !trip.newTripMode && (
            <p className="guide" style={{ padding: "6px 10px" }}>
              {trip.surfaceState === "loading" ? "正在载入旅行…" : trip.connected ? "还没有旅行，点上面的「新建旅行」开始第一趟。" : "本地演示里还没有旅行。"}
            </p>
          )}
        </div>
        <div className="ds-foot">
          <button type="button" className="user" aria-label="我的" onClick={() => goPage("me")}>
            <span>{trip.connected ? "受邀试用" : "本地演示"}</span>
            <b>我</b>
          </button>
          <button type="button" className="ghost mini" onClick={() => goPage("me")}>
            <Icon name="settings" /> 设置
          </button>
        </div>
      </aside>
      {sideOpen && <button type="button" className="ds-backdrop" aria-label="关闭导航" onClick={() => setSideOpen(false)} />}
      <div className="ds-main">
        <div className="ds-mobilebar">
          <button type="button" className="ico" aria-label="打开导航" onClick={() => setSideOpen(true)}>
            <Icon name="menu" />
          </button>
          <span className="ds-mobiletitle">{trip.tripTitle}</span>
          <button type="button" className="primary mini" onClick={() => trip.startNewTrip()}>
            <Icon name="route" /> 新建旅行
          </button>
        </div>
        <main id="app" className={live ? "locked" : ""}>
          {trip.browsingPast && trip.page !== "me" && (
            <p className="guide" style={{ marginBottom: 10 }}>
              正在查看「{trip.tripTitle}」。
              <button type="button" className="link" onClick={trip.returnToCurrent}>
                返回当前旅行
              </button>
            </p>
          )}
          {children}
        </main>
      </div>
      <PlanDrawer />
      {deleteTarget && (
        <Modal title="删除这趟旅行" onClose={() => setDeleteTarget(null)}>
          <p>确定删除「{deleteTarget.title}」吗？删除后这趟旅行和行程计划会从列表移除，无法恢复。</p>
          <div className="actions">
            <button
              type="button"
              className="primary"
              onClick={() => {
                const target = deleteTarget;
                setDeleteTarget(null);
                void trip.deleteTrip(target.id);
              }}
            >
              确认删除
            </button>
            <button type="button" className="ghost" onClick={() => setDeleteTarget(null)}>
              取消
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

export function Banner({ children, tone }: { children: ReactNode; tone?: "warn" }) {
  return <p className={tone === "warn" ? "warn" : "guide"}>{children}</p>;
}
