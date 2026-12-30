import type { Activity, ActivityStatus, TripRecord } from "./types";

type PlanActivity = {
  id: string;
  name: string;
  place?: string;
  day: number;
  start: string;
  end?: string;
  status: string;
  locked?: boolean;
  reservation?: boolean;
  kind?: string;
  date?: string;
  depart_date?: string;
  arrive_date?: string;
  check_in?: string;
  from_station?: string;
  to_station?: string;
  cost_slot?: number | null;
};

type PlanCost = {
  slot: number;
  name: string;
  unit_fen: number;
  quantity: number;
  activity_id?: string | null;
};

export type ServerPlan = {
  trip_id: string;
  revision: number;
  known_fen: number;
  remaining_fen: number | null;
  unknown_slots?: unknown;
  plan: {
    city?: string;
    dates?: string[];
    activities?: PlanActivity[];
    costs?: PlanCost[];
  };
};

export type ExpenseItem = {
  expense_id: string;
  slot: number | null;
  title: string;
  category: string;
  amount_fen: number;
  source: string;
  refund_status: string;
  created_at: string;
  active: boolean;
};

export type ExpenseSummary = {
  trip_id: string;
  budget_fen: number;
  planned_fen: number;
  spent_fen: number;
  unplanned_fen: number;
  slot_spent_fen: number;
  refunded_fen: number;
  remaining_fen: number | null;
  plan_remaining_fen: number | null;
  unknown_slots: unknown;
  items: ExpenseItem[];
};

const statuses = new Set<ActivityStatus>(["planned", "confirmed", "visited", "cancelled", "unknown"]);

export function mapActivities(plan: ServerPlan): Activity[] {
  const costs = plan.plan.costs || [];
  return [...(plan.plan.activities || [])]
    .sort((left, right) => left.day - right.day || String(left.start).localeCompare(String(right.start)) || String(left.id).localeCompare(String(right.id)))
    .map((item) => {
    const slot = costs.find((row) => row.activity_id === item.id);
    const fen = slot ? slot.unit_fen * slot.quantity : null;
    const status = statuses.has(item.status as ActivityStatus) ? (item.status as ActivityStatus) : "planned";
    const kind = String(item.kind || "");
    const transport = kind === "train" ? "火车" : kind === "lodging" ? "住宿" : item.reservation ? "固定交通" : "待定";
    const date = String(item.date || item.depart_date || item.check_in || "").slice(0, 10);
    return {
      id: item.id,
      day: Number.isFinite(Number(item.day)) ? Number(item.day) : 1,
      time: item.start,
      title: item.name,
      place: item.place || item.name,
      transport,
      minutes: null,
      costYuan: fen === null ? null : fen / 100,
      status,
      locked: Boolean(item.locked),
      ...(date ? { date } : {}),
      ...(kind ? { kind } : {}),
      ...(item.end ? { endTime: item.end } : {}),
      ...(item.from_station ? { fromStation: item.from_station } : {}),
      ...(item.to_station ? { toStation: item.to_station } : {}),
    };
  });
}

function formatDates(dates: string[] | undefined): string {
  const clean = (dates || []).filter(Boolean);
  if (!clean.length) return "日期待定";
  if (clean.length === 1) return clean[0];
  return `${clean[0]} – ${clean[clean.length - 1]}`;
}

export function mapTrip(
  row: { trip_id: string; title: string; status?: string; city?: string; dates?: string[]; created_at?: string },
  plan?: ServerPlan | null,
): TripRecord {
  const activities = plan ? mapActivities(plan) : [];
  const cancelled = new Set(activities.filter((item) => item.status === "cancelled").map((item) => item.id));
  const dates = plan?.plan.dates || row.dates || [];
  return {
    id: row.trip_id,
    title: row.title || "未命名旅行",
    dates: formatDates(dates),
    city: plan?.plan.city || row.city || "未选择",
    createdAt: row.created_at || "",
    year: new Date().getFullYear(),
    phase: row.status === "deleted" ? "ended" : activities.length ? "ongoing" : "upcoming",
    pinned: false,
    cover: "",
    summary: activities.length ? `${plan?.plan.city || "行程"} · 第 ${plan?.revision} 版` : "这趟还是空白的。",
    places: activities.filter((item) => !cancelled.has(item.id)).map((item) => item.place),
    notes: [],
    journalTitle: "手账",
    journalText: "",
    companionNote: "",
    photos: [],
    activities,
    messages: [],
    timeline: activities.map((item) => ({ label: `第${item.day}天 ${item.time}`, text: `${item.title} · ${item.place}` })),
  };
}
