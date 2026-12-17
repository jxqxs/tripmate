import { useState, type ReactNode } from "react";
import { phaseLabel } from "../data/mock";
import { useTrip } from "../state/store";
import type { PageId, TripPhase, TripRecord } from "../types";

const functions: { id: PageId; label: string; icon: string }[] = [
  { id: "companion", label: "搭子", icon: "侣" },
  { id: "plan", label: "行程", icon: "途" },
  { id: "quest", label: "奇遇", icon: "遇" },
  { id: "journal", label: "手账", icon: "页" },
  { id: "records", label: "旅行记录", icon: "录" },
];

const mobileNav: { id: PageId; label: string; icon: string }[] = [
  { id: "companion", label: "搭子", icon: "侣" },
  { id: "plan", label: "行程", icon: "途" },
  { id: "quest", label: "奇遇", icon: "遇" },
  { id: "journal", label: "手账", icon: "页" },
  { id: "records", label: "旅行", icon: "录" },
];

export function DemoTag() {
  return <span className="rounded-full bg-mist px-2 py-0.5 text-xs text-sage-deep">演示数据</span>;
}

export function SideNav() {
  const trip = useTrip();
  const [query, setQuery] = useState("");
  const [upcomingOpen, setUpcomingOpen] = useState(false);
  const hits = trip.search(query);
  const ongoing = trip.trips.filter((item) => item.phase === "ongoing");
  const upcoming = trip.trips.filter((item) => item.phase === "upcoming");
  const ended = trip.trips.filter((item) => item.phase === "ended");
  const recent = ended.slice(0, 3);
  const pinnedExtra = ended.filter((item) => item.pinned && !recent.some((row) => row.id === item.id));
  const history = [...pinnedExtra, ...recent];

  return (
    <nav className="sticky top-0 hidden h-screen w-[300px] shrink-0 flex-col border-r border-line bg-card/80 p-4 lg:flex" aria-label="主导航">
      <p className="font-hand text-3xl text-sage-deep">TripMate</p>
      <div className="mt-4 grid gap-2">
        <button type="button" className="rounded-2xl bg-sage px-3 text-white" onClick={trip.createTrip}>新建旅行</button>
        <label className="sr-only" htmlFor="trip-search">搜索旅行与回忆</label>
        <input
          id="trip-search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="搜索旅行与回忆"
          className="rounded-2xl border border-line bg-cream px-3 py-2 text-sm"
        />
        {query && (
          <div className="grid gap-1 rounded-2xl bg-mist p-2">
            {hits.map((hit) => (
              <button key={`${hit.kind}-${hit.label}-${hit.tripId}`} type="button" className="rounded-xl px-2 text-left text-sm hover:bg-white" onClick={() => { trip.openHit(hit); setQuery(""); }}>
                <span className="text-xs text-sage-deep">{hit.kind}</span>
                <span className="mt-0.5 block">{hit.label}</span>
              </button>
            ))}
            {!hits.length && <p className="px-2 text-sm">没有对上的旅行、地点、笔记或手账。</p>}
          </div>
        )}
      </div>
      <div className="mt-4 grid gap-1">
        {functions.map((item) => (
          <button key={item.id} type="button" onClick={() => trip.setPage(item.id)} className={`flex items-center gap-3 rounded-2xl px-3 text-left ${trip.page === item.id ? "bg-sage text-white" : "hover:bg-mist"}`}>
            <span aria-hidden="true">{item.icon}</span>
            {item.label}
          </button>
        ))}
      </div>
      <div className="mt-4 min-h-0 flex-1 space-y-4 overflow-y-auto pr-1">
        <TripGroup title="正在进行" trips={ongoing} />
        <section>
          <button type="button" className="px-1 text-sm text-sage-deep" onClick={() => setUpcomingOpen((value) => !value)}>即将出发 · {upcomingOpen ? "收起" : "展开"}</button>
          {upcomingOpen && <TripGroup title="" trips={upcoming} />}
        </section>
        <TripGroup title="已结束" trips={history} />
      </div>
      <button type="button" className="mt-2 px-2 text-left text-sm text-sage-deep" onClick={() => trip.setPage("records")}>查看全部</button>
      <button type="button" className="mt-3 flex items-center gap-3 rounded-2xl px-2 text-left hover:bg-mist" onClick={() => trip.setPage("me")}>
        <span className="grid h-10 w-10 place-items-center rounded-full bg-apricot">{trip.persona === "gentle" ? "温" : "气"}</span>
        <span>我的与设置<span className="block text-xs text-sage-deep">账号、偏好和授权</span></span>
      </button>
    </nav>
  );
}

function TripGroup({ title, trips }: { title: string; trips: TripRecord[] }) {
  const store = useTrip();
  return (
    <section>
      {title && <h2 className="text-xs text-sage-deep">{title}</h2>}
      <div className="mt-2 grid gap-2">
        {trips.map((item) => (
          <div key={item.id} className={`flex items-center gap-1 rounded-2xl px-2 ${store.viewingId === item.id ? "bg-mist" : ""}`}>
            <button type="button" className="min-w-0 flex-1 text-left" onClick={() => store.openTrip(item.id)}>
              <span className="flex items-center justify-between gap-2">
                <strong className="truncate text-sm">{item.title}</strong>
                {item.id === store.currentTripId && <span className="shrink-0 text-xs text-sage-deep">当前</span>}
              </span>
              <span className="block truncate text-xs text-sage-deep">{item.dates} · {phaseLabel[item.phase]}</span>
            </button>
            <button type="button" className="shrink-0 px-2 text-xs text-sage-deep" aria-label={item.pinned ? `取消固定${item.title}` : `固定${item.title}`} onClick={() => store.togglePin(item.id)}>{item.pinned ? "已固定" : "固定"}</button>
          </div>
        ))}
      </div>
    </section>
  );
}

export function BottomNav() {
  const { page, setPage } = useTrip();
  return (
    <nav className="fixed inset-x-0 bottom-0 z-20 grid grid-cols-5 border-t border-line bg-card/95 px-1 py-1 lg:hidden" aria-label="主导航">
      {mobileNav.map((item) => (
        <button key={item.id} type="button" onClick={() => setPage(item.id)} className={`flex min-h-14 flex-col items-center justify-center rounded-2xl text-xs ${page === item.id ? "bg-sage text-white" : ""}`}>
          <span aria-hidden="true" className="text-base">{item.icon}</span>
          {item.label}
        </button>
      ))}
    </nav>
  );
}

export function TripBar() {
  const trip = useTrip();
  const [open, setOpen] = useState(false);
  return (
    <header className="mb-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-sm text-sage-deep">{trip.tripDates} · {phaseLabel[trip.tripPhase]}</p>
          <h1 className="text-2xl font-medium">{trip.tripTitle}</h1>
          {trip.searchHint && <p className="text-sm text-sage-deep">搜索来到：{trip.searchHint}</p>}
        </div>
        <div className="flex items-center gap-2">
          <button type="button" className="rounded-full border border-line bg-white px-3 text-sm lg:hidden" onClick={() => setOpen(true)}>查看其他旅行</button>
          <button type="button" className="grid h-11 w-11 place-items-center rounded-full bg-apricot lg:hidden" aria-label="我的与设置" onClick={() => trip.setPage("me")}>{trip.persona === "gentle" ? "温" : "气"}</button>
        </div>
      </div>
      {trip.browsingPast && (
        <p className="mt-3 flex flex-wrap items-center gap-2 rounded-2xl bg-white px-3 py-2 text-sm">
          正在查看{trip.tripPhase === "ended" ? "已结束的" : "另一趟"}「{trip.tripTitle}」。出行状态仍是杭州。
          <button type="button" className="rounded-full bg-sage px-3 text-white" onClick={trip.returnToCurrent}>返回当前旅行</button>
        </p>
      )}
      {open && <TripSheet onClose={() => setOpen(false)} />}
    </header>
  );
}

function TripSheet({ onClose }: { onClose: () => void }) {
  const trip = useTrip();
  const groups: TripPhase[] = ["ongoing", "upcoming", "ended"];
  return (
    <div className="fixed inset-0 z-30 bg-ink/30 lg:hidden" onClick={onClose}>
      <div className="absolute inset-x-0 bottom-0 max-h-[80vh] overflow-y-auto rounded-t-[28px] bg-cream p-4" onClick={(event) => event.stopPropagation()}>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-medium">查看其他旅行</h2>
          <button type="button" className="rounded-full border border-line bg-white px-3" onClick={onClose}>关闭</button>
        </div>
        {groups.map((phase) => (
          <section key={phase} className="mt-3">
            <h3 className="text-sm text-sage-deep">{phaseLabel[phase]}</h3>
            {trip.trips.filter((item) => item.phase === phase).map((item) => (
              <button key={item.id} type="button" className="mt-2 w-full rounded-2xl bg-white px-3 text-left" onClick={() => { trip.openTrip(item.id); onClose(); }}>
                <strong>{item.title}</strong>
                <span className="block text-sm text-sage-deep">{item.dates} · {phaseLabel[item.phase]}{item.id === trip.currentTripId ? " · 当前出行" : ""}</span>
              </button>
            ))}
          </section>
        ))}
      </div>
    </div>
  );
}

export function Shell({ children, summary = true, tripBar = true }: { children: ReactNode; summary?: boolean; tripBar?: boolean }) {
  return (
    <div className="min-h-screen bg-cream text-ink lg:grid lg:grid-cols-[300px_minmax(0,1fr)_320px]">
      <SideNav />
      <main className="mx-auto w-full max-w-[430px] px-4 pb-28 pt-4 lg:mx-0 lg:max-w-[720px] lg:px-8 lg:pb-10 lg:pt-8">
        {tripBar && <TripBar />}
        {children}
      </main>
      <aside className={`${summary ? "hidden lg:block" : "hidden"} border-l border-line bg-card/70 p-5`}>
        {summary ? <Summary /> : null}
      </aside>
      <BottomNav />
    </div>
  );
}

function Summary() {
  const { activities, knownCost, lodgingPending, journalAdded, cafeNote, relief, tripTitle, live, browsingPast } = useTrip();
  const today = activities.filter((item) => item.day === 1 && item.status !== "cancelled");
  return (
    <div className="sticky top-6 grid gap-4">
      <p className="font-hand text-2xl">{tripTitle}</p>
      {browsingPast && <p className="text-sm text-sage-deep">这是正在查看的旅行，不是当前出行。</p>}
      <section>
        <h2 className="text-sm text-sage-deep">{live ? "今日安排" : "这趟安排"}</h2>
        <ul className="mt-2 grid gap-2 text-sm">
          {today.map((item) => (
            <li key={item.id}>{item.time} {item.title}</li>
          ))}
          {!today.length && <li>这一天还空着。</li>}
        </ul>
      </section>
      <section className="rounded-3xl bg-mist p-4">
        <h2 className="text-sm">已知花费</h2>
        <p className="mt-1 text-2xl">{activities.length ? `¥${knownCost}` : "待核"}</p>
        <p className="text-sm">{lodgingPending && live ? "住宿待核" : live ? "住宿已填写" : "按当时记录"}</p>
      </section>
      {live && (
        <section>
          <h2 className="text-sm text-sage-deep">待确认</h2>
          <p className="mt-2 text-sm">{relief === "open" ? "下午减负方案还等你点头。" : "没有待确认的行程改动。"}</p>
        </section>
      )}
      <section>
        <h2 className="text-sm text-sage-deep">最近素材</h2>
        <p className="mt-2 text-sm">{live ? (journalAdded ? cafeNote : "奇遇短评还没放入手账。") : "历史手账留在原页。"}</p>
      </section>
    </div>
  );
}

export function Banner({ children }: { children: ReactNode }) {
  return <p className="rounded-2xl border border-line bg-white px-3 py-2 text-sm">{children}</p>;
}
