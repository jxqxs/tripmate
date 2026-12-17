import { useState } from "react";
import { Banner, DemoTag, Shell } from "../components/Chrome";
import { Timeline } from "../components/Cards";
import { yuan } from "../data/mock";
import { useTrip } from "../state/store";

export function PlanPage() {
  const trip = useTrip();
  const [day, setDay] = useState<1 | 2>(1);
  const [mode, setMode] = useState<"timeline" | "route">("timeline");
  const [loading, setLoading] = useState(false);
  const items = trip.activities.filter((item) => item.day === day);
  return (
    <Shell summary>
      <header>
        <p className="mt-2">已知费用 {yuan(trip.activities.length ? trip.knownCost : null)}{trip.live ? "，住宿待核" : ""}</p>
        <DemoTag />
      </header>
      <div className="mt-4 flex gap-2">
        {[1, 2].map((value) => (
          <button key={value} type="button" className={`rounded-full px-4 ${day === value ? "bg-sage text-white" : "bg-white"}`} onClick={() => setDay(value as 1 | 2)}>第 {value} 天</button>
        ))}
        <button type="button" className="rounded-full border border-line bg-white px-4" onClick={() => setMode(mode === "timeline" ? "route" : "timeline")}>{mode === "timeline" ? "路线示意" : "地点列表"}</button>
      </div>
      {!items.length && <p className="paper mt-6 rounded-[28px] border border-line p-6">这一趟还没有活动。你可以先写一个必须赶到的时间。</p>}
      {mode === "route" ? (
        <section className="mt-4 rounded-[28px] border border-line bg-white p-4">
          <h2 className="font-medium">文字路线</h2>
          <p className="mt-2 text-sm">地图暂不可用。路线仍按顺序可读：{trip.activities.map((item) => item.place).filter((place, index, list) => list.indexOf(place) === index).join(" → ") || "还没有地点"}。</p>
          <Banner>断桥到雷峰塔的步行用时暂时没查到，已确认的车站时间不受影响。</Banner>
        </section>
      ) : (
        <div className="mt-5">{items.length > 0 && <Timeline items={items} readOnly={!trip.live} />}</div>
      )}
      <article className="mt-4 rounded-[28px] border border-dashed border-apricot bg-white p-4">
        <div className="flex justify-between"><h2>返程车次查询</h2><span className="text-sm">条件已变</span></div>
        <p className="mt-2">G7342 杭州东 → 上海虹桥 · ¥246起</p>
        <p className="text-sm text-sage-deep">来源 演示数据 · 适用于 4月19日 · 查询于 4月17日 21:04</p>
        <p className="mt-2 text-sm">这张旧卡不计入本次费用。</p>
        <button type="button" className="mt-3 rounded-full border border-line px-4" onClick={() => { setLoading(true); window.setTimeout(() => setLoading(false), 700); }}>{loading ? "正在查路线" : "刷新查询"}</button>
      </article>
      {trip.showDiff && (
        <section className="fixed inset-x-0 bottom-16 z-30 rounded-t-[28px] border border-line bg-white p-4 shadow-xl lg:static lg:mt-4 lg:rounded-[28px]">
          <h2 className="font-medium">新旧差异</h2>
          <p className="mt-2 text-sm">原来 15:10 雷峰塔，公交 25 分钟，¥40。</p>
          <p className="text-sm">现在 15:10 湖边看树影，原地 10 分钟，¥0。17:00 返程仍锁定。</p>
          <div className="mt-3 flex gap-2">
            <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={trip.confirmRelief}>确认调整</button>
            <button type="button" className="rounded-full border border-line px-4" onClick={() => trip.setShowDiff(false)}>先不改</button>
          </div>
        </section>
      )}
    </Shell>
  );
}
