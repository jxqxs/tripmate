import { useEffect, useState } from "react";
import { Modal, Shell } from "../components/Chrome";
import { Icon } from "../components/icons";
import { useTrip } from "../state/store";
import type { TripStoryItem } from "../types";

const kindLabel = { visit: "旅行片段", quest: "奇遇完成", moment: "旅行片段", journal: "手账" } as const;

function tripTime(iso: string | undefined, zone: string) {
  if (!iso) return "未记录";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: zone || "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZoneName: "longOffset",
  }).formatToParts(date);
  const pick = (type: string) => parts.find((part) => part.type === type)?.value || "";
  const offset = (pick("timeZoneName") || "GMT+00:00").replace("GMT", "UTC");
  return `${pick("year")}-${pick("month")}-${pick("day")} ${pick("hour")}:${pick("minute")}（${offset}）`;
}

function mergeRecords(items: TripStoryItem[]): TripStoryItem[] {
  // 只在来源 ID 完全一致时合并奇遇与其派生原话，保留奇遇原入口、授权动作和回跳。
  const questBySource = new Map<string, TripStoryItem>();
  const momentBySource = new Map<string, TripStoryItem>();
  for (const item of items) {
    if (item.kind === "quest" && item.source_ref) questBySource.set(item.source_ref, item);
    if (item.kind === "moment" && item.source_ref && !momentBySource.has(item.source_ref)) momentBySource.set(item.source_ref, item);
  }
  const emitted = new Set<string>();
  const output: TripStoryItem[] = [];
  for (const item of items) {
    const ref = item.source_ref || "";
    const matchesQuest = !!ref && questBySource.has(ref);
    if (item.kind === "quest" && matchesQuest) {
      const moment = momentBySource.get(ref);
      const combined: TripStoryItem = moment
        ? {
            ...item,
            moment_id: moment.id,
            occurred_on: moment.occurred_on || item.occurred_on,
            recorded_at: moment.recorded_at || item.recorded_at,
            text: item.text || moment.text,
            fragment: item.fragment || moment.fragment,
          }
        : item;
      output.push(combined);
      emitted.add(ref);
      continue;
    }
    if (item.kind === "moment" && matchesQuest) {
      if (emitted.has(ref)) continue;
      const quest = questBySource.get(ref)!;
      output.push({
        ...quest,
        moment_id: item.id,
        occurred_on: item.occurred_on || quest.occurred_on,
        recorded_at: item.recorded_at || quest.recorded_at,
        text: quest.text || item.text,
        fragment: quest.fragment || item.fragment,
      });
      emitted.add(ref);
      continue;
    }
    output.push(item);
  }
  return output;
}
export function RecordsPage() {
  const trip = useTrip();
  const [correcting, setCorrecting] = useState<TripStoryItem>();
  const [draft, setDraft] = useState("");
  const [forget, setForget] = useState<{ id: string; journals: { title: string }[]; badges: { title: string; before: string; after: string }[] }>();
  useEffect(() => {
    if (trip.connected) void trip.loadRecords();
  }, [trip.connected, trip.recordTripId, trip.recordBadgeId, trip.currentTripId]);
  const trips = trip.recordBadgeId ? trip.badgeTrips : trip.trips.map((item) => ({ trip_id: item.id, title: item.title, status: item.phase, items: [] as TripStoryItem[] }));
  const current = trips.find((item) => item.trip_id === trip.recordTripId) || trips[0];
  const badge = trip.badges.find((item) => item.id === trip.recordBadgeId);
  const zone = trip.notice?.timezone || "Asia/Shanghai";
  const visibleRecords = mergeRecords(trip.tripRecords);
  return (
    <Shell>
      <div className="heading">
        <div>
          <h1>旅行记录</h1>
          <p>{badge ? `解锁依据 · ${badge.title}` : "按旅行回看足迹、奇遇与留下的原话"}</p>
        </div>
        {trip.recordBadgeId ? (
          <button type="button" className="ghost" onClick={trip.clearBadgeSources}>
            清除筛选
          </button>
        ) : (
          <button type="button" className="soft" onClick={() => trip.pickRecordTrip(trip.currentTripId)}>
            当前旅行
          </button>
        )}
      </div>
      <div className="entries">
        <div className="list">
          {trips.map((item) => (
            <button key={item.trip_id} type="button" className={`trip${current?.trip_id === item.trip_id ? " active" : ""}`} onClick={() => trip.pickRecordTrip(item.trip_id)}>
              <span>
                <b>{item.title}</b>
                <small>{item.status === "ended" ? "已结束" : "进行中"}</small>
              </span>
            </button>
          ))}
          {!trips.length && <p className="guide">{trip.recordBadgeId ? "没有贡献这枚成就的旅行。" : "还没有旅行。"}</p>}
        </div>
        <section className="panel events">
          <div className="triphead">
            <h2 className="ink">{current?.title || trip.tripTitle}</h2>
            <button type="button" className="mini primary" onClick={() => trip.setPage("journal")}>
              <Icon name="book" /> 打开手账
            </button>
          </div>
          {visibleRecords.map((item) => (
            <article key={`${item.kind}-${item.id}`} className="entry">
              <div className="line">
                <small>
                  {item.kind === "moment" || item.moment_id
                    ? `发生日期：${item.occurred_on || "未指定"}　记录时间：${tripTime(item.recorded_at || item.at, zone)}`
                    : item.at
                      ? tripTime(item.at, zone)
                      : "这趟旅行"}
                </small>
                <span className={`chip ${item.kind === "quest" ? "warm" : ""}`}>{kindLabel[item.kind]}</span>
                {item.in_journal && <span className="chip on">已入手账</span>}
                {item.selected && <span className="chip">已选素材</span>}
              </div>
              <h3>{item.title}</h3>
              <p>{item.text || (item.kind === "quest" ? "仅确认完成，没有保存小记。" : "")}</p>
              {(item.kind === "quest" || item.kind === "moment") && (
                <div className="actions">
                  {item.kind === "quest" && item.state === "done" && (
                    <button type="button" className="mini soft" onClick={() => void (item.in_journal ? trip.revokeRecord(item.id) : trip.joinRecord(item.id, item.text || ""))}>
                      {item.in_journal ? "移出手账" : "加入手账"}
                    </button>
                  )}
                  {item.fragment && (
                    <button
                      type="button"
                      className="mini ghost"
                      onClick={() => {
                        void trip.openFragment(item.fragment);
                      }}
                    >
                      查看片段
                    </button>
                  )}
                  {(item.kind === "moment" || item.moment_id) && (
                    <button
                      type="button"
                      className="mini ghost"
                      onClick={() => {
                        setCorrecting(item);
                        setDraft(item.text);
                      }}
                    >
                      改原话
                    </button>
                  )}
                  {item.kind === "quest" && item.state === "done" && (
                    <button type="button" className="mini warn" onClick={() => void trip.previewForget(item.id).then(setForget)}>
                      删除记录
                    </button>
                  )}
                </div>
              )}
            </article>
          ))}
          {trip.recordsState === "loading" && <p className="guide">正在读取记录</p>}
          {trip.recordsState === "error" && (
            <p className="warn">
              记录没有读出来。
              <button type="button" className="link" onClick={() => void trip.loadRecords()}>
                重试
              </button>
            </p>
          )}
          {!trip.tripRecords.length && trip.recordsState !== "loading" && trip.recordsState !== "error" && <div className="blank">这趟还没有可核对的发生记录。</div>}
        </section>
      </div>
      {correcting && (
        <Modal title="更正旅行原话" onClose={() => setCorrecting(undefined)}>
          <div className="compare">
            <small>当前</small>
            {correcting.text}
          </div>
          <textarea className="note" value={draft} onChange={(event) => setDraft(event.target.value)} />
          <div className="actions">
            <button
              type="button"
              className="primary"
              onClick={() => {
                void trip.correctRecord(correcting.moment_id || correcting.id, correcting.text, draft);
                setCorrecting(undefined);
              }}
            >
              确认更正
            </button>
            <button type="button" className="ghost" onClick={() => setCorrecting(undefined)}>
              取消
            </button>
          </div>
        </Modal>
      )}
      {forget && (
        <Modal title="删除来源" onClose={() => setForget(undefined)}>
          <p>删除后会重算成就进度。完成记录和手账引用都会拿掉。</p>
          {forget.journals.map((item) => (
            <p key={item.title}>受影响手账：{item.title}</p>
          ))}
          {forget.badges.map((item) => (
            <p key={item.title}>
              {item.title}　{item.before} → {item.after}
            </p>
          ))}
          <div className="actions">
            <button
              type="button"
              className="primary"
              onClick={() => {
                void trip.confirmForget(forget.id);
                setForget(undefined);
              }}
            >
              确认删除
            </button>
            <button type="button" className="ghost" onClick={() => setForget(undefined)}>
              取消
            </button>
          </div>
        </Modal>
      )}
    </Shell>
  );
}
