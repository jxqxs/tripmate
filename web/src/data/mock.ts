import type { Activity, ChatMessage, MemoryItem, Preference, SearchHit, ServiceLink, TripRecord } from "../types";

export const trip = {
  id: "hangzhou",
  title: "杭州两日慢游",
  dates: "4月18日 – 4月19日",
  city: "杭州",
};

export const emptyTrip = {
  id: "draft",
  title: "还没写下来的下一趟",
  dates: "日期待定",
  city: "未选择",
};

export const photos = {
  lake: "/photos/lake.jpg",
  street: "/photos/street.jpg",
  coffee: "/photos/coffee.jpg",
  food: "/photos/food.jpg",
};

export const initialActivities: Activity[] = [
  { id: "rail-in", day: 1, time: "08:12", title: "抵达杭州东", place: "杭州东站", transport: "高铁", minutes: 55, costYuan: 248, status: "visited", locked: true },
  { id: "breakfast", day: 1, time: "09:30", title: "河坊街吃点热的", place: "河坊街", transport: "步行", minutes: 20, costYuan: 86, status: "visited" },
  { id: "bridge", day: 1, time: "11:00", title: "断桥看水面", place: "白堤断桥", transport: "步行", minutes: 15, costYuan: 0, status: "confirmed" },
  { id: "lunch", day: 1, time: "12:40", title: "湖边随便坐", place: "湖滨", transport: "步行", minutes: null, costYuan: null, status: "unknown" },
  { id: "tower", day: 1, time: "15:10", title: "雷峰塔", place: "雷峰塔", transport: "公交", minutes: 25, costYuan: 40, status: "planned" },
  { id: "return", day: 1, time: "17:00", title: "返程前到达车站", place: "杭州东站", transport: "地铁", minutes: 35, costYuan: 246, priceSuffix: "起", status: "confirmed", locked: true },
  { id: "causeway", day: 2, time: "10:00", title: "白堤慢慢走", place: "白堤", transport: "步行", minutes: 40, costYuan: 0, status: "planned" },
  { id: "stay", day: 2, time: "15:00", title: "住宿", place: "待你填写", transport: "待定", minutes: null, costYuan: null, status: "unknown" },
];

export const reliefActivity: Activity = {
  id: "shade",
  day: 1,
  time: "15:10",
  title: "湖边看树影",
  place: "断桥附近",
  transport: "原地",
  minutes: 10,
  costYuan: 0,
  status: "planned",
};

export function greeting(persona: "gentle" | "genki") {
  if (persona === "genki") {
    return "搭子来了。杭州这两天已经摊在桌上，返程还锁着。想把下午放轻，还是先找一个不用赶路的小发现？";
  }
  return "你到了就好。杭州这两天不用赶，返程也锁好了。想先看今天的安排，还是先坐一会儿？";
}

export const initialMessages = (persona: "gentle" | "genki"): ChatMessage[] => [
  { id: "hello", role: "companion", text: greeting(persona), time: "08:20" },
];

export const initialPreferences: Preference[] = [
  { id: "late", label: "一般不早起", source: "你在出发前确认过", temporary: false },
  { id: "tired", label: "今天下午想少走一点", source: "刚才这句“今天有点累”", temporary: true },
];

export const initialMemories: MemoryItem[] = [
  { id: "shade-note", text: "湖边的树影会让我觉得松一点。", source: "4月18日 · 断桥" },
];

export const services: ServiceLink[] = [
  { id: "map", name: "地图和天气", state: "connected" },
  { id: "train", name: "火车票", state: "auth_required" },
  { id: "hotel", name: "酒店", state: "unavailable" },
  { id: "vision", name: "云端看图", state: "auth_required" },
];

export const statusLabel: Record<Activity["status"], string> = {
  planned: "计划",
  confirmed: "已确认",
  visited: "实际到访",
  cancelled: "已取消",
  unknown: "待核实",
};

export function yuan(value: number | null, suffix = "") {
  if (value === null) return "待核";
  return `¥${value}${suffix}`;
}

export const phaseLabel = {
  ongoing: "正在进行",
  upcoming: "即将出发",
  ended: "已结束",
} as const;

export const catalog: TripRecord[] = [
  {
    id: "hangzhou",
    title: "杭州两日慢游",
    dates: "4月18日 – 4月19日",
    city: "杭州",
    year: 2026,
    phase: "ongoing",
    pinned: true,
    cover: photos.lake,
    summary: "沿白堤走到断桥，返程锁在杭州东。下午还可以放轻。",
    places: ["杭州东站", "河坊街", "白堤断桥", "湖滨", "雷峰塔"],
    notes: ["湖边的树影会让我觉得松一点。"],
    journalTitle: "湖边这一页",
    journalText: "坐在湖边看树影，风很轻。",
    companionNote: "树影自己会进画面。这句话留你的，我只坐在旁边。",
    photos: [photos.lake, photos.street, photos.coffee],
    activities: initialActivities,
    messages: initialMessages("gentle"),
    timeline: [
      { label: "4月18日 上午", text: "到了杭州东，先在河坊街吃了热的。" },
      { label: "4月18日 中午", text: "断桥的水面还在，午饭费用待核。" },
      { label: "4月18日 傍晚", text: "返程仍锁定在杭州东。" },
    ],
  },
  {
    id: "qingdao",
    title: "青岛周末",
    dates: "5月2日 – 5月3日",
    city: "青岛",
    year: 2026,
    phase: "upcoming",
    pinned: false,
    cover: photos.street,
    summary: "还没出发。只记下了海边走走，不设提醒。",
    places: ["栈桥"],
    notes: [],
    journalTitle: "还没写的一页",
    journalText: "",
    companionNote: "",
    photos: [photos.street],
    activities: [
      { id: "qd-walk", day: 1, time: "15:00", title: "海边走走", place: "栈桥", transport: "步行", minutes: 40, costYuan: null, status: "planned" },
    ],
    messages: [{ id: "qd-1", role: "companion", text: "青岛还没到。出发前我不会提前提醒你。", time: "已记下" }],
    timeline: [{ label: "出发前", text: "只有一个海边的念头，行程还没锁。" }],
  },
  {
    id: "suzhou",
    title: "苏州一日",
    dates: "3月8日",
    city: "苏州",
    year: 2026,
    phase: "ended",
    pinned: false,
    cover: photos.street,
    summary: "平江路走得很慢，园子只进了一处。",
    places: ["平江路", "拙政园"],
    notes: ["园子里的白墙比路线更记得住。"],
    journalTitle: "白墙",
    journalText: "在平江路拐进一条窄巷，墙是白的。",
    companionNote: "这一天已经结束。我把原句留着，不再提醒出发。",
    photos: [photos.street, photos.food, photos.coffee],
    activities: [
      { id: "sz-1", day: 1, time: "10:00", title: "平江路", place: "平江路", transport: "步行", minutes: 50, costYuan: 0, status: "visited" },
      { id: "sz-2", day: 1, time: "14:00", title: "拙政园", place: "拙政园", transport: "步行", minutes: 70, costYuan: 80, status: "visited" },
    ],
    messages: [
      { id: "sz-m", role: "companion", text: "苏州那天你说白墙更好看。这句话留在当时。", time: "3月8日" },
    ],
    timeline: [
      { label: "上午", text: "从平江路慢慢走进去。" },
      { label: "下午", text: "拙政园看完就返程了。" },
    ],
  },
  {
    id: "chengdu",
    title: "成都三天",
    dates: "11月12日 – 11月14日",
    city: "成都",
    year: 2025,
    phase: "ended",
    pinned: false,
    cover: photos.food,
    summary: "火锅和茶馆占了两晚，宽窄巷子只是路过。",
    places: ["宽窄巷子", "人民公园"],
    notes: ["辣比路线清楚。"],
    journalTitle: "一顿热的",
    journalText: "晚上那顿火锅比白天的巷子更像成都。",
    companionNote: "已经结束的口味，我不会再拿来提醒你。",
    photos: [photos.food, photos.street, photos.coffee],
    activities: [
      { id: "cd-1", day: 1, time: "19:00", title: "吃火锅", place: "宽窄巷子", transport: "步行", minutes: 90, costYuan: 128, status: "visited" },
    ],
    messages: [{ id: "cd-m", role: "user", text: "辣比路线清楚。", time: "11月12日" }],
    timeline: [{ label: "第一晚", text: "火锅，费用记的是当时的一顿。" }],
  },
  {
    id: "xiamen",
    title: "厦门慢游",
    dates: "8月2日 – 8月5日",
    city: "厦门",
    year: 2025,
    phase: "ended",
    pinned: false,
    cover: photos.lake,
    summary: "鼓浪屿没有排满，晚上多数在海边坐着。",
    places: ["鼓浪屿", "沙坡尾"],
    notes: ["风大的时候就不走路了。"],
    journalTitle: "风大的晚上",
    journalText: "沙坡尾的灯比路线亮。",
    companionNote: "这趟已经结束。",
    photos: [photos.lake, photos.food],
    activities: [
      { id: "xm-1", day: 1, time: "16:00", title: "海边坐着", place: "沙坡尾", transport: "步行", minutes: 30, costYuan: 0, status: "visited" },
    ],
    messages: [{ id: "xm-m", role: "companion", text: "厦门的风你后来没再提。记录停在这里。", time: "8月2日" }],
    timeline: [{ label: "傍晚", text: "在沙坡尾坐下，没有再加行程。" }],
  },
  {
    id: "kyoto",
    title: "京都秋日",
    dates: "11月3日 – 11月6日",
    city: "京都",
    year: 2024,
    phase: "ended",
    pinned: false,
    cover: photos.street,
    summary: "哲学之道走了一半，剩下的时间在咖啡店。",
    places: ["哲学之道"],
    notes: ["红叶只记了一种颜色。"],
    journalTitle: "一种红",
    journalText: "路上最清楚的是一种偏暗的红。",
    companionNote: "旧旅行只供回看。",
    photos: [photos.street, photos.coffee],
    activities: [
      { id: "ky-1", day: 1, time: "09:30", title: "哲学之道", place: "哲学之道", transport: "步行", minutes: 40, costYuan: 0, status: "visited" },
    ],
    messages: [{ id: "ky-m", role: "user", text: "红叶只记了一种颜色。", time: "11月3日" }],
    timeline: [{ label: "上午", text: "哲学之道走到一半就停了。" }],
  },
  {
    id: "dali",
    title: "大理",
    dates: "4月20日 – 4月23日",
    city: "大理",
    year: 2024,
    phase: "ended",
    pinned: false,
    cover: photos.lake,
    summary: "洱海边待了两天，古城只去过一次。",
    places: ["洱海", "大理古城"],
    notes: ["海比古城安静。"],
    journalTitle: "海边",
    journalText: "洱海的风把下午都吹慢了。",
    companionNote: "这是更早的一页。",
    photos: [photos.lake, photos.street, photos.food],
    activities: [
      { id: "dl-1", day: 1, time: "14:00", title: "看海", place: "洱海", transport: "骑行", minutes: 60, costYuan: 30, status: "visited" },
    ],
    messages: [{ id: "dl-m", role: "user", text: "海比古城安静。", time: "4月20日" }],
    timeline: [{ label: "下午", text: "在洱海边停留。" }],
  },
];

export function searchTrips(trips: TripRecord[], query: string, livePlaces: string[] = []): SearchHit[] {
  const text = query.trim();
  if (!text) return [];
  const hits: SearchHit[] = [];
  for (const trip of trips) {
    if (`${trip.title}${trip.city}${trip.dates}`.includes(text)) {
      hits.push({ tripId: trip.id, kind: "旅行", label: trip.title, detail: `${trip.city} · ${trip.dates}` });
    }
    const places = trip.id === "hangzhou" && livePlaces.length ? livePlaces : trip.places;
    for (const place of places) {
      if (place.includes(text)) hits.push({ tripId: trip.id, kind: "地点", label: place, detail: trip.title });
    }
    for (const note of trip.notes) {
      if (note.includes(text)) hits.push({ tripId: trip.id, kind: "笔记", label: note, detail: trip.title });
    }
    if (`${trip.journalTitle}${trip.journalText}`.includes(text)) {
      hits.push({ tripId: trip.id, kind: "手账", label: trip.journalTitle, detail: trip.title });
    }
  }
  return hits.slice(0, 8);
}
