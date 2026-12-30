import { useState } from "react";
import { statusLabel, yuan } from "../data/mock";
import { useTrip } from "../state/store";
import type { Activity, ItineraryLeg } from "../types";
import { formatLegSummary } from "./ItineraryPreview";

export function Timeline({ items, readOnly = false, legs = [] }: { items: Activity[]; readOnly?: boolean; legs?: ItineraryLeg[] }) {
  return (
    <ol className="relative grid gap-4 border-l border-dashed border-sage/40 pl-5">
      {items.map((item, index) => {
        const previous = index > 0 ? items[index - 1] : null;
        const leg = previous
          ? legs.find((edge) => edge.from_id === previous.id && edge.to_id === item.id && (edge.day === item.day || !edge.day))
          : undefined;
        return (
        <li key={item.id} className={item.status === "cancelled" ? "opacity-60" : ""}>
          <span className="absolute -left-[7px] mt-2 h-3 w-3 rounded-full bg-sage" />
          {leg && (
            <p className="itin-leg" style={{ marginLeft: 0, marginBottom: 6 }}>
              <span>↓</span>
              <em>{formatLegSummary(leg)}</em>
            </p>
          )}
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
        );
      })}
    </ol>
  );
}

function PlaceActions({ item }: { item: Activity }) {
  const { updateActivity, connected, proposeCancel } = useTrip();
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-3">
      <div className="flex flex-wrap gap-2">
        <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => setOpen((value) => !value)}>查看详情</button>
        {item.locked ? (
          <span className="rounded-full bg-apricot/30 px-3 py-2 text-sm">这项已锁定</span>
        ) : (
          <>
            {!connected && <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => updateActivity(item.id, { locked: true })}>锁定</button>}
            {!connected && <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => updateActivity(item.id, { title: `${item.place}茶歇`, status: "planned" })}>替换</button>}
            <button type="button" className="rounded-full border border-line px-3 text-sm" onClick={() => (connected ? void proposeCancel(item.id) : updateActivity(item.id, { status: "cancelled" }))}>取消</button>
            {!connected && <button type="button" className="rounded-full bg-sage px-3 text-sm text-white" onClick={() => updateActivity(item.id, { status: "visited" })}>确认到访</button>}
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
