import type { Activity, ItineraryLeg } from "../types";

const MODE_TEXT: Record<string, string> = {
  walk: "步行",
  drive: "驾车",
  transit: "公交",
  bike: "骑行",
};

const STATUS_TEXT: Record<string, string> = {
  planned: "计划",
  confirmed: "已确认",
  visited: "已到访",
  cancelled: "已取消",
  unknown: "待定",
};

export function formatLegSummary(leg: ItineraryLeg): string {
  const mode = leg.mode_label || MODE_TEXT[leg.mode] || "步行";
  const parts: string[] = [];
  if (leg.duration_s !== null && leg.duration_s !== undefined) {
    const minutes = Math.max(1, Math.round(leg.duration_s / 60));
    parts.push(`${leg.estimated ? "约 " : ""}${minutes} 分钟`);
  }
  if (leg.distance_m !== null && leg.distance_m !== undefined) {
    const distance = leg.distance_m >= 1000 ? `${(leg.distance_m / 1000).toFixed(1)} 公里` : `${Math.round(leg.distance_m)} 米`;
    parts.push(`${leg.estimated ? "约 " : ""}${distance}`);
  }
  if (!parts.length) return "距离待核实";
  return `${mode}${leg.estimated ? "约" : ""}${parts.join(" · ")}`;
}

function isScenic(activity: Activity): boolean {
  const kind = String(activity.kind || "");
  return !kind || kind === "visit";
}

function dayTitle(day: number, dates: string[], activities: Activity[]): string {
  if (day <= 0) {
    const date = activities.find((item) => item.date)?.date;
    return `行程前${date ? ` · ${date}` : ""}`;
  }
  if (dates.length && day > dates.length) {
    const date = activities.find((item) => item.date)?.date;
    return `行程后${date ? ` · ${date}` : ""}`;
  }
  const date = dates[day - 1] || activities.find((item) => item.date)?.date || "";
  return `第 ${day} 天${date ? ` · ${date}` : ""}`;
}

export function ItineraryPreview({
  activities,
  legs,
  dates,
  day,
  compact = false,
}: {
  activities: Activity[];
  legs: ItineraryLeg[];
  dates: string[];
  day?: number;
  compact?: boolean;
}) {
  const visible = activities.filter((item) => item.status !== "cancelled");
  const days = day !== undefined
    ? [day]
    : Array.from(new Set(visible.map((item) => item.day))).sort((left, right) => left - right);
  if (!days.length) return null;
  return (
    <div className={`itin-list${compact ? " compact" : ""}`}>
      {days.map((currentDay) => {
        const rows = visible
          .filter((item) => item.day === currentDay)
          .slice()
          .sort((left, right) => String(left.time).localeCompare(String(right.time)) || String(left.id).localeCompare(String(right.id)));
        if (!rows.length) return null;
        return (
          <section key={currentDay} className="itin-day">
            <div className="itin-dayhead">
              <b>{dayTitle(currentDay, dates, rows)}</b>
              <span>{rows.length} 项</span>
            </div>
            <div className="itin-rows">
              {rows.map((item, index) => {
                const previous = index > 0 ? rows[index - 1] : null;
                const leg = previous
                  ? legs.find((edge) => edge.day === currentDay && edge.from_id === previous.id && edge.to_id === item.id)
                  : undefined;
                const gapNeedsLeg = Boolean(previous && leg) || Boolean(previous && isScenic(previous) && isScenic(item));
                const title = item.place && item.place !== item.title ? item.place : "";
                return (
                  <div key={item.id} className="itin-rowwrap">
                    {gapNeedsLeg && (
                      <div className={`itin-leg${leg ? "" : " unknown"}`}>
                        <span>↓</span>
                        <em>{leg ? formatLegSummary(leg) : "距离待核实"}</em>
                      </div>
                    )}
                    <div className={`itin-item${item.status === "visited" ? " past" : ""}`}>
                      <time>
                        {item.time}
                        {item.endTime && item.endTime !== item.time ? `–${item.endTime}` : ""}
                      </time>
                      <div className="itin-main">
                        <b>{item.title}</b>
                        {title && <small>{title}</small>}
                      </div>
                      <span className={`itin-tag${item.status === "visited" ? " done" : ""}`}>
                        {item.costYuan !== null && item.costYuan !== undefined ? `¥${item.costYuan} · ` : ""}
                        {STATUS_TEXT[item.status] || item.status}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        );
      })}
    </div>
  );
}
