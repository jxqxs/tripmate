import { useState } from "react";
import { DemoTag } from "./Chrome";
import { statusLabel, yuan } from "../data/mock";
import { useTrip } from "../state/store";
import type { Activity } from "../types";

export function InfoCard({
  title,
  lines,
  kind,
}: {
  title: string;
  lines: string[];
  kind?: string;
}) {
  return (
    <article className="rounded-3xl border border-line bg-white p-4 shadow-[0_8px_24px_rgba(41,61,53,0.05)]">
      <div className="flex items-center justify-between gap-3">
        <h3 className="font-medium">{title}</h3>
        <DemoTag />
      </div>
      {kind && <p className="mt-1 text-xs text-sage-deep">{kind}</p>}
      <ul className="mt-3 grid gap-1 text-sm">
        {lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </article>
  );
}

export function ReliefCard() {
  const { setShowDiff, confirmRelief, keepPlan, setPage } = useTrip();
  return (
    <article className="rounded-3xl border border-apricot/70 bg-white p-4">
      <div className="flex items-center justify-between">
        <h3 className="font-medium">下午减负方案</h3>
        <DemoTag />
      </div>
      <ul className="mt-3 grid gap-1 text-sm">
        <li>减少：雷峰塔登塔</li>
        <li>改为：断桥附近看树影</li>
        <li>少走约 25 分钟</li>
        <li>门票 ¥40 不再计入，住宿仍待核</li>
      </ul>
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className="rounded-full border border-line px-4" onClick={() => { setShowDiff(true); setPage("plan"); }}>查看差异</button>
        <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={confirmRelief}>确认调整</button>
        <button type="button" className="rounded-full border border-line px-4" onClick={keepPlan}>保持原计划</button>
      </div>
    </article>
  );
}

export function Timeline({ items, readOnly = false }: { items: Activity[]; readOnly?: boolean }) {
  return (
    <ol className="relative grid gap-4 border-l border-dashed border-sage/40 pl-5">
      {items.map((item) => (
        <li key={item.id} className={item.status === "cancelled" ? "opacity-60" : ""}>
          <span className="absolute -left-[7px] mt-2 h-3 w-3 rounded-full bg-sage" />
          <article className="rounded-3xl border border-line bg-white p-4">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <time>{item.time}</time>
              <span className="rounded-full bg-mist px-2 py-0.5 text-xs">{statusLabel[item.status]}</span>
              {item.locked && <span className="rounded-full bg-apricot/30 px-2 py-0.5 text-xs">已锁定</span>}
            </div>
            <h3 className={`mt-2 text-lg ${item.status === "cancelled" ? "line-through" : ""}`}>{item.title}</h3>
            <p className="text-sm text-sage-deep">{item.place} · {item.transport} · {item.minutes === null ? "用时待核" : `${item.minutes} 分钟`}</p>
            <p className="mt-1">{yuan(item.costYuan, item.priceSuffix ?? "")}</p>
            {!readOnly && <PlaceActions item={item} />}
          </article>
        </li>
      ))}
    </ol>
  );
}

function PlaceActions({ item }: { item: Activity }) {
  const { updateActivity } = useTrip();
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-3">
      <div className="flex flex-wrap gap-2">
        <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => setOpen((value) => !value)}>查看详情</button>
        {item.locked ? (
          <span className="rounded-full bg-apricot/30 px-3 py-2 text-sm">这项已锁定</span>
        ) : (
          <>
            <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => updateActivity(item.id, { locked: true })}>锁定</button>
            <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => updateActivity(item.id, { title: `${item.place}茶歇`, status: "planned" })}>替换</button>
            <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => updateActivity(item.id, { status: "cancelled" })}>取消</button>
            <button type="button" className="rounded-full bg-sage px-3 text-sm text-white" onClick={() => updateActivity(item.id, { status: "visited" })}>确认到访</button>
          </>
        )}
      </div>
      {open && (
        <p className="mt-2 text-sm text-sage-deep">
          {item.place} · 来源 演示数据 · 适用于 4月18日 · 查询 08:10 · {item.costYuan === null ? "费用待核" : `${yuan(item.costYuan, item.priceSuffix ?? "")}`}
        </p>
      )}
    </div>
  );
}

export function QuestCard() {
  const trip = useTrip();
  if (trip.scene === "idle" || trip.questSkipped) {
    return (
      <article className="paper rounded-[28px] border border-line p-6 text-center">
        <p className="font-hand text-3xl text-sage-deep">这一会儿就这样</p>
        <p className="mt-3">没有要完成的事。你可以继续坐着，或者换一个眼前的场景。</p>
        {trip.questSkipped && <p className="mt-2 text-sm text-sage-deep">跳过不会扣掉任何进度。</p>}
      </article>
    );
  }
  if (trip.scene === "cafe") {
    return (
      <article className="overflow-hidden rounded-[28px] border border-line bg-white">
        <img src="/photos/coffee.jpg" alt="一杯咖啡放在木桌上" className="h-52 w-full object-cover" />
        <div className="p-4">
          <DemoTag />
          <h3 className="mt-3 font-hand text-3xl">这一杯，最让你记住的是什么味道？</h3>
          <p className="mt-2 text-sm text-sage-deep">咖啡馆 · 预计 5 分钟 · 额外费用 ¥0 · 可以只写一句</p>
          <label className="mt-4 block text-sm" htmlFor="taste">一句短评</label>
          <textarea id="taste" value={trip.cafeNote} onChange={(event) => trip.setCafeNote(event.target.value)} rows={3} className="mt-1 w-full rounded-2xl border border-line bg-cream p-3" />
          <div className="mt-3 flex gap-2" aria-label="可选评分">
            {[1, 2, 3, 4, 5].map((score) => (
              <button key={score} type="button" className={`h-11 w-11 rounded-full ${trip.cafeScore >= score ? "bg-apricot" : "bg-mist"}`} onClick={() => trip.setCafeScore(score)}>{score}</button>
            ))}
          </div>
          {!trip.cafeSaved ? (
            <button type="button" className="mt-4 rounded-full bg-sage px-4 text-white" onClick={trip.saveCafe}>记下这句</button>
          ) : (
            <button type="button" className="mt-4 rounded-full bg-apricot px-4" onClick={trip.addQuestToJournal}>加入今日手账</button>
          )}
        </div>
      </article>
    );
  }
  if (trip.scene === "mountain") {
    return (
      <article className="rounded-[28px] border border-line bg-white p-4">
        <DemoTag />
        <h3 className="mt-3 font-hand text-3xl">记下现在山色里最明显的一种颜色</h3>
        <p className="mt-2 text-sm">泰山午后 · 和建议一致的是暖色山壁 · 预计 3 分钟 · ¥0</p>
        <p className="mt-3">不必拍照。你可以说“赭石”或者只是看一会儿。</p>
      </article>
    );
  }
  return (
    <article className="overflow-hidden rounded-[28px] border border-line bg-white">
      <img src="/photos/lake.jpg" alt="湖面和近处的树影" className="h-56 w-full object-cover" />
      <div className="p-4">
        <DemoTag />
        <p className="mt-3 text-sm text-sage-deep">西湖水边 · 依据是你现在能看见的水面</p>
        <h3 className="mt-1 font-hand text-3xl">把树影和水面一起留进画面</h3>
        <p className="mt-2">手机放低一点，让树影占上半，水面留下一条安静的边。预计 8 分钟，不产生额外费用。</p>
        {trip.questMode === "game" && <p className="mt-3 rounded-2xl bg-mist px-3 py-2 text-sm">徽章「树影」 {trip.lakeTried ? "1/1" : "0/1"} · 跳过也不影响</p>}
        <div className="mt-4 flex flex-wrap gap-2">
          <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={trip.tryLake}>{trip.lakeTried ? "已自己完成" : "想试试"}</button>
          <button type="button" className="rounded-full border border-line px-4" onClick={() => trip.setScene("cafe")}>换一个</button>
          <button type="button" className="rounded-full border border-line px-4" onClick={trip.skipQuest}>只聊聊</button>
        </div>
      </div>
    </article>
  );
}

export function JournalCanvas() {
  const trip = useTrip();
  const wash = trip.bgApplied;
  return (
    <article
      id="journal-sheet"
      className={`paper relative mx-auto aspect-[3/4] w-full max-w-[420px] overflow-hidden rounded-[28px] border border-line p-4 shadow-[0_12px_30px_rgba(41,61,53,0.06)] ${trip.template === "postcard" ? "bg-[#f7f1e4]" : ""}`}
      style={wash ? { backgroundImage: "linear-gradient(160deg, rgba(233,170,120,0.28), rgba(107,142,121,0.18) 46%, rgba(255,253,248,0.2))" } : undefined}
    >
      <span className="tape absolute left-8 top-0 h-7 w-16 -rotate-6" />
      <span className="stamp absolute right-4 top-4 px-3 py-2 text-xs">杭州</span>
      <p className="font-hand text-4xl">{trip.template === "postcard" ? "一页明信片" : "湖边这一页"}</p>
      <p className="text-sm text-sage-deep">4月18日 · 西湖 · 已确认</p>
      <div className="mt-4 grid grid-cols-3 gap-2">
        {trip.photoOrder.map((src) => (
          <img key={src} src={src} alt="" className="h-24 w-full rounded-2xl object-cover" />
        ))}
      </div>
      <p className="mt-4 text-[15px] leading-7">{trip.sentence}</p>
      {trip.journalAdded && <p className="mt-2 text-sm">奇遇短评：{trip.cafeNote}</p>}
      <p className="mt-4 border-t border-dashed border-sage/40 pt-3 text-sm"><span className="font-hand text-xl">搭子留言</span> {trip.companionNote}</p>
    </article>
  );
}
