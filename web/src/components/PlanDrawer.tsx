import { useEffect, useMemo, useState } from "react";
import { Timeline } from "./Timeline";
import { Modal } from "./Modal";
import { yuan } from "../data/mock";
import { useTrip } from "../state/store";

export function PlanSheet() {
  const trip = useTrip();
  const availableDays = useMemo(() => {
    const days = Array.from(new Set(trip.activities.filter((item) => item.status !== "cancelled").map((item) => item.day)));
    if (trip.planDates.length) {
      for (let index = 1; index <= trip.planDates.length; index += 1) days.push(index);
    }
    const sorted = Array.from(new Set(days)).sort((left, right) => left - right);
    return sorted.length ? sorted : [1];
  }, [trip.activities, trip.planDates]);
  const [day, setDay] = useState<number>(availableDays[0]);
  const [mode, setMode] = useState<"timeline" | "route">("timeline");
  const [loading, setLoading] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  useEffect(() => {
    if (!availableDays.includes(day)) setDay(availableDays[0]);
  }, [availableDays, day]);
  const items = trip.activities
    .filter((item) => item.day === day && item.status !== "cancelled")
    .slice()
    .sort((left, right) => String(left.time).localeCompare(String(right.time)) || String(left.id).localeCompare(String(right.id)));
  const dayLabel = day <= 0 ? "行程前" : day > trip.planDates.length && trip.planDates.length ? "行程后" : `第 ${day} 天`;
  const dayDate = trip.planDates[day - 1] || items.find((item) => item.date)?.date || "";
  return (
    <>
      <header>
        <p className="text-sm text-sage-deep">{trip.tripDates} · {trip.tripCity}</p>
        <h1 className="font-hand text-3xl">{trip.tripTitle}</h1>
        <p className="mt-2">
          计划消费 {trip.expenseSummary ? yuan(Math.round(trip.expenseSummary.planned_fen / 100)) : yuan(trip.activities.length ? trip.knownCost : null)}
          {trip.expenseSummary ? ` · 已消费 ${yuan(Math.round(trip.expenseSummary.spent_fen / 100))}` : ""}
          {trip.expenseSummary && trip.expenseSummary.remaining_fen !== null ? ` · 预算剩余 ${yuan(Math.round(trip.expenseSummary.remaining_fen / 100))}` : ""}
          {trip.live ? "，住宿待核" : ""}
        </p>
        <span className="mt-1 inline-block rounded-full bg-mist px-2 py-0.5 text-xs text-sage-deep">
          {trip.connected ? "受邀试用 · 服务端数据" : "演示数据"}
        </span>
        {trip.connected && trip.planRevision > 0 && <p className="text-sm text-sage-deep">计划第 {trip.planRevision} 版</p>}
        {trip.connected && trip.currentTripId && (
          <button type="button" className="ghost mini mt-2" onClick={() => setConfirmDelete(true)}>
            删除这趟旅行
          </button>
        )}
        {!trip.connected && trip.demoMode && !trip.activities.length && (
          <button type="button" className="mt-3 rounded-full bg-sage px-4 text-white" onClick={() => void trip.seedSample()}>
            载入青禾市样例
          </button>
        )}
      </header>
      {confirmDelete && (
        <Modal title="删除这趟旅行" onClose={() => setConfirmDelete(false)}>
          <p>删除后这趟旅行和行程计划会从列表移除，对话里也不能再查看这份计划。</p>
          <div className="actions">
            <button
              type="button"
              className="primary"
              onClick={() => {
                setConfirmDelete(false);
                void trip.deleteTrip(trip.currentTripId);
              }}
            >
              确认删除
            </button>
            <button type="button" className="ghost" onClick={() => setConfirmDelete(false)}>
              取消
            </button>
          </div>
        </Modal>
      )}
      {trip.connected && trip.expenseSummary && <ExpenseLedger />}
      <div className="mt-4 flex flex-wrap gap-2">
        {availableDays.map((value) => (
          <button key={value} type="button" className={`rounded-full px-4 ${day === value ? "bg-sage text-white" : "bg-white"}`} onClick={() => setDay(value)}>
            {value <= 0 ? "行程前" : value > trip.planDates.length && trip.planDates.length ? "行程后" : `第 ${value} 天`}
          </button>
        ))}
        <button type="button" className="rounded-full border border-line bg-white px-4" onClick={() => setMode(mode === "timeline" ? "route" : "timeline")}>{mode === "timeline" ? "路线示意" : "地点列表"}</button>
      </div>
      {trip.pendingProposal && (
        <section className="mt-4 rounded-[28px] border border-apricot bg-white p-4">
          <h2 className="font-medium">待确认的行程改动</h2>
          <p className="mt-2 text-sm">{trip.pendingProposal.summary}</p>
          <p className="mt-1 text-sm text-sage-deep">确认前计划保持原样。</p>
          <div className="mt-3 flex gap-2">
            <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={() => void trip.confirmRelief()}>确认调整</button>
            <button type="button" className="rounded-full border border-line px-4" onClick={() => void trip.keepProposal()}>先不改</button>
          </div>
        </section>
      )}
      {!items.length && <p className="paper mt-6 rounded-[28px] border border-line p-6">这一趟还没有活动。你可以先写一个必须赶到的时间。</p>}
      {mode === "route" ? (
        <section className="mt-4 rounded-[28px] border border-line bg-white p-4">
          <h2 className="font-medium">文字路线</h2>
          <p className="mt-2 text-sm">地图暂不可用。路线仍按顺序可读：{trip.activities.map((item) => item.place).filter((place, index, list) => list.indexOf(place) === index).join(" → ") || "还没有地点"}。</p>
          <p className="mt-2 rounded-2xl border border-line bg-white px-3 py-2 text-sm">断桥到雷峰塔的步行用时暂时没查到，已确认的车站时间不受影响。</p>
        </section>
      ) : (
        <>
          <div className="mt-4">
            <p className="text-sm text-sage-deep">{dayLabel}{dayDate ? ` · ${dayDate}` : ""} · 相邻景点会标出距离与通行耗时</p>
          </div>
          <div className="mt-3">{items.length > 0 && <Timeline items={items} readOnly={!trip.live} legs={trip.itineraryLegs} />}</div>
        </>
      )}
      {!trip.connected && (
        <article className="mt-4 rounded-[28px] border border-dashed border-apricot bg-white p-4">
          <div className="flex justify-between"><h2>返程车次查询</h2><span className="text-sm">条件已变</span></div>
          <p className="mt-2">G7342 杭州东 → 上海虹桥 · ¥246起</p>
          <p className="text-sm text-sage-deep">来源 演示数据 · 适用于 4月19日 · 查询于 4月17日 21:04</p>
          <p className="mt-2 text-sm">这张旧卡不计入本次费用。</p>
          <button type="button" className="mt-3 rounded-full border border-line px-4" onClick={() => { setLoading(true); window.setTimeout(() => setLoading(false), 700); }}>{loading ? "正在查路线" : "刷新查询"}</button>
        </article>
      )}
      {trip.showDiff && !trip.pendingProposal && (
        <section className="mt-4 rounded-[28px] border border-line bg-white p-4">
          <h2 className="font-medium">新旧差异</h2>
          <p className="mt-2 text-sm">原来 15:10 雷峰塔，公交 25 分钟，¥40。</p>
          <p className="text-sm">现在 15:10 湖边看树影，原地 10 分钟，¥0。17:00 返程仍锁定。</p>
          <div className="mt-3 flex gap-2">
            <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={() => void trip.confirmRelief()}>确认调整</button>
            <button type="button" className="rounded-full border border-line px-4" onClick={() => trip.setShowDiff(false)}>先不改</button>
          </div>
          {trip.exportWarning && <p className="mt-3 rounded-2xl border border-apricot bg-white px-3 py-2 text-sm">{trip.exportWarning}</p>}
        </section>
      )}
    </>
  );
}

export function PlanDrawer() {
  const trip = useTrip();
  useEffect(() => {
    if (!trip.planDrawer) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") trip.closePlan();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [trip.planDrawer, trip.closePlan]);
  if (!trip.planDrawer) return null;
  return (
    <div className="fixed inset-0 z-40" role="dialog" aria-modal="true" aria-labelledby="plan-drawer-title">
      <button type="button" className="absolute inset-0 bg-ink/30" aria-label="关闭行程" onClick={trip.closePlan} />
      <aside className="sheet-left absolute inset-y-0 left-0 flex w-[min(440px,92vw)] flex-col border-r border-line bg-cream shadow-[12px_0_40px_rgba(41,61,53,0.12)]">
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <h2 id="plan-drawer-title" className="font-medium">这趟行程</h2>
          <button type="button" className="rounded-full border border-line bg-white px-3" onClick={trip.closePlan}>关闭</button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
          <PlanSheet />
        </div>
      </aside>
    </div>
  );
}


function ExpenseLedger() {
  const trip = useTrip();
  const summary = trip.expenseSummary;
  const [title, setTitle] = useState("");
  const [amount, setAmount] = useState("");
  const [category, setCategory] = useState("餐饮");
  const [busy, setBusy] = useState(false);
  const [hint, setHint] = useState("");
  const [confirmId, setConfirmId] = useState("");
  if (!summary) return null;
  const budget = summary.budget_fen > 0 ? yuan(Math.round(summary.budget_fen / 100)) : "未设置";
  const remaining = summary.remaining_fen === null ? "不限" : yuan(Math.round(summary.remaining_fen / 100));
  const items = (summary.items || []).filter((item) => item.active);
  async function submit() {
    const value = Number(amount);
    if (!title.trim() || !Number.isFinite(value) || value <= 0) {
      setHint("请填写消费项目和大于 0 的金额。");
      return;
    }
    setBusy(true);
    setHint("");
    try {
      await trip.addExpense(title, value, category);
      setTitle("");
      setAmount("");
    } catch {
      setHint("这笔账没有记上，请再试一次。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="mt-4 rounded-[28px] border border-line bg-white p-4">
      <h2 className="font-medium">行程账本</h2>
      <div className="mt-3 grid grid-cols-2 gap-2 text-sm">
        <p>总预算：{budget}</p>
        <p>计划消费：{yuan(Math.round(summary.planned_fen / 100))}</p>
        <p>已消费：{yuan(Math.round(summary.spent_fen / 100))}</p>
        <p>预算剩余：{remaining}</p>
      </div>
      <div className="mt-3 flex flex-wrap items-end gap-2">
        <label className="text-sm">
          消费项目
          <input className="ml-2 rounded-full border border-line px-3 py-1" value={title} onChange={(event) => setTitle(event.target.value.slice(0, 40))} placeholder="如 海南鸡饭" />
        </label>
        <label className="text-sm">
          金额（元）
          <input className="ml-2 w-24 rounded-full border border-line px-3 py-1" type="number" min="0" step="0.01" value={amount} onChange={(event) => setAmount(event.target.value)} placeholder="20" />
        </label>
        <label className="text-sm">
          分类
          <select className="ml-2 rounded-full border border-line bg-white px-3 py-1" value={category} onChange={(event) => setCategory(event.target.value)}>
            {["餐饮", "交通", "住宿", "门票", "购物", "娱乐", "其他"].map((name) => (
              <option key={name} value={name}>{name}</option>
            ))}
          </select>
        </label>
        <button type="button" className="rounded-full bg-sage px-4 text-white" disabled={busy} onClick={() => void submit()}>
          {busy ? "记账中…" : "记一笔"}
        </button>
      </div>
      {hint && <p className="mt-2 text-sm text-amber-700">{hint}</p>}
      {items.length > 0 ? (
        <ul className="mt-3 space-y-2 text-sm">
          {items.map((item) => (
            <li key={item.expense_id} className="flex items-center justify-between gap-2 rounded-2xl border border-line px-3 py-2">
              <span>
                {item.title} · {item.category} · {yuan(Math.round(item.amount_fen / 100))}
                {item.slot === null ? "（计划外）" : "（行程项）"}
              </span>
              {confirmId === item.expense_id ? (
                <span className="flex gap-2">
                  <button type="button" className="rounded-full bg-sage px-3 text-white" onClick={() => { setConfirmId(""); void trip.deleteExpense(item.expense_id); }}>确认删除</button>
                  <button type="button" className="rounded-full border border-line px-3" onClick={() => setConfirmId("")}>取消</button>
                </span>
              ) : (
                <button type="button" className="rounded-full border border-line px-3" onClick={() => setConfirmId(item.expense_id)}>删除</button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-3 text-sm text-sage-deep">还没有消费记录，可以在对话里说“我花了20买海南鸡饭”，也可以在这里记一笔。</p>
      )}
    </section>
  );
}
