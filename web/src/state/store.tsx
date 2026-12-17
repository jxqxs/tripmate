import { createContext, useContext, useState, type ReactNode } from "react";
import {
  catalog,
  greeting,
  initialActivities,
  initialMemories,
  initialMessages,
  initialPreferences,
  photos,
  reliefActivity,
  searchTrips,
} from "../data/mock";
import type {
  Activity,
  BgStatus,
  ChatMessage,
  MemoryItem,
  PageId,
  PersonaId,
  Preference,
  QuestMode,
  QuestScene,
  SearchHit,
  TripMoment,
  TripPhase,
  TripRecord,
} from "../types";

interface Store {
  page: PageId;
  setPage: (page: PageId) => void;
  currentTripId: string;
  viewingId: string;
  live: boolean;
  browsingPast: boolean;
  tripTitle: string;
  tripDates: string;
  tripCity: string;
  tripPhase: TripPhase;
  trips: TripRecord[];
  openTrip: (id: string) => void;
  returnToCurrent: () => void;
  createTrip: () => void;
  togglePin: (id: string) => void;
  search: (query: string) => SearchHit[];
  openHit: (hit: SearchHit) => void;
  searchHint: string;
  experience: TripMoment[];
  persona: PersonaId;
  setPersona: (persona: PersonaId) => void;
  activities: Activity[];
  messages: ChatMessage[];
  draft: string;
  setDraft: (value: string) => void;
  attachment?: string;
  setAttachment: (value?: string) => void;
  sending: boolean;
  sendFailed: boolean;
  send: (text?: string) => void;
  retrySend: () => void;
  relief: "hidden" | "open" | "kept";
  updateActivity: (id: string, patch: Partial<Activity>) => void;
  showDiff: boolean;
  setShowDiff: (open: boolean) => void;
  confirmRelief: () => void;
  keepPlan: () => void;
  knownCost: number;
  lodgingPending: boolean;
  scene: QuestScene;
  setScene: (scene: QuestScene) => void;
  questMode: QuestMode;
  setQuestMode: (mode: QuestMode) => void;
  questSkipped: boolean;
  skipQuest: () => void;
  cafeNote: string;
  setCafeNote: (value: string) => void;
  cafeScore: number;
  setCafeScore: (value: number) => void;
  cafeSaved: boolean;
  saveCafe: () => void;
  journalAdded: boolean;
  addQuestToJournal: () => void;
  lakeTried: boolean;
  tryLake: () => void;
  template: "paper" | "postcard";
  setTemplate: (template: "paper" | "postcard") => void;
  photoOrder: string[];
  cyclePhoto: () => void;
  movePhoto: (index: number, direction: -1 | 1) => void;
  sentence: string;
  setSentence: (value: string) => void;
  sentenceEdited: boolean;
  polished?: string;
  showPolished: boolean;
  polish: () => void;
  useOriginal: () => void;
  usePolished: () => void;
  bg: BgStatus;
  bgApplied: boolean;
  generateBg: (fail?: boolean) => void;
  applyBg: () => void;
  keepJournal: () => void;
  savedJournal: boolean;
  saveJournal: () => void;
  preferences: Preference[];
  updatePreference: (id: string, label: string) => void;
  removePreference: (id: string) => void;
  memories: MemoryItem[];
  removeMemory: (id: string) => void;
  locationOn: boolean;
  visionOn: boolean;
  memoryOn: boolean;
  nudgeOn: boolean;
  setToggle: (key: "locationOn" | "visionOn" | "memoryOn" | "nudgeOn", value: boolean) => void;
  companionNote: string;
}

const Ctx = createContext<Store | null>(null);

function nowLabel() {
  const date = new Date();
  return `${date.getHours()}:${String(date.getMinutes()).padStart(2, "0")}`;
}

export function TripProvider({ children }: { children: ReactNode }) {
  const [page, setPage] = useState<PageId>("companion");
  const currentTripId = "hangzhou";
  const [trips, setTrips] = useState<TripRecord[]>(catalog);
  const [viewingId, setViewingId] = useState(currentTripId);
  const [searchHint, setSearchHint] = useState("");
  const [persona, setPersonaState] = useState<PersonaId>("gentle");
  const [activities, setActivities] = useState<Activity[]>(initialActivities);
  const [messages, setMessages] = useState<ChatMessage[]>(initialMessages("gentle"));
  const [draft, setDraft] = useState("");
  const [attachment, setAttachment] = useState<string>();
  const [sending, setSending] = useState(false);
  const [sendFailed, setSendFailed] = useState(false);
  const [pendingText, setPendingText] = useState("");
  const [relief, setRelief] = useState<Store["relief"]>("hidden");
  const [showDiff, setShowDiff] = useState(false);
  const [scene, setSceneState] = useState<QuestScene>("lake");
  const [questMode, setQuestMode] = useState<QuestMode>("natural");
  const [questSkipped, setQuestSkipped] = useState(false);
  const [cafeNote, setCafeNote] = useState("");
  const [cafeScore, setCafeScore] = useState(0);
  const [cafeSaved, setCafeSaved] = useState(false);
  const [journalAdded, setJournalAdded] = useState(false);
  const [lakeTried, setLakeTried] = useState(false);
  const [template, setTemplate] = useState<Store["template"]>("paper");
  const [photoOrder, setPhotoOrder] = useState([photos.lake, photos.street, photos.coffee]);
  const [sentence, setSentenceState] = useState("坐在湖边看树影，风很轻。");
  const [sentenceEdited, setSentenceEdited] = useState(false);
  const [polished, setPolished] = useState<string>();
  const [showPolished, setShowPolished] = useState(false);
  const [bg, setBg] = useState<BgStatus>("idle");
  const [bgApplied, setBgApplied] = useState(false);
  const [savedJournal, setSavedJournal] = useState(false);
  const [preferences, setPreferences] = useState<Preference[]>(initialPreferences.filter((item) => !item.temporary));
  const [memories, setMemories] = useState<MemoryItem[]>(initialMemories);
  const [locationOn, setLocationOn] = useState(false);
  const [visionOn, setVisionOn] = useState(false);
  const [memoryOn, setMemoryOn] = useState(false);
  const [nudgeOn, setNudgeOn] = useState(false);

  const viewing = trips.find((item) => item.id === viewingId) ?? trips[0];
  const live = viewing.id === currentTripId;
  const browsingPast = !live;
  const shownActivities = live ? activities : viewing.activities;
  const knownCost = shownActivities
    .filter((item) => item.status !== "cancelled" && item.costYuan !== null)
    .reduce((sum, item) => sum + (item.costYuan ?? 0), 0);
  const experience: TripMoment[] = live
    ? shownActivities.filter((item) => item.status !== "cancelled").map((item) => ({ label: `第${item.day}天 ${item.time}`, text: `${item.title} · ${item.place}` }))
    : viewing.timeline;

  function push(message: ChatMessage) {
    setMessages((list) => [...list, message]);
  }

  function replyFor(text: string, photo?: string): ChatMessage[] {
    const time = nowLabel();
    const mine: ChatMessage = { id: crypto.randomUUID(), role: "user", text, time, photo };
    if (text.includes("累")) {
      setRelief("open");
      if (!preferences.some((item) => item.id === "tired")) {
        setPreferences((list) => [
          { id: "tired", label: "今天下午想少走一点", source: "刚才这句“今天有点累”", temporary: true },
          ...list,
        ]);
      }
      const tone =
        persona === "genki"
          ? "先开休息模式。雷峰塔可以不去，断桥这里就能把树影留下来。"
          : "那我们先把下午放轻。雷峰塔不必去，湖边看树影就够了。返程仍然锁着。";
      return [
        mine,
        { id: crypto.randomUUID(), role: "companion", text: tone, time, kind: "relief" },
      ];
    }
    if (text.includes("安排")) {
      return [
        mine,
        {
          id: crypto.randomUUID(),
          role: "companion",
          text: "今天先沿白堤走到断桥。午饭还没核价，下午的雷峰塔可以改成原地停留。",
          time,
          kind: "weather",
        },
      ];
    }
    if (text.includes("发现") || text.includes("附近")) {
      return [
        mine,
        {
          id: crypto.randomUUID(),
          role: "companion",
          text: "你就在湖边。不必再走一段路，树影和水面现在就在眼前。",
          time,
          kind: "place",
        },
      ];
    }
    if (text.includes("手账") || text.includes("照片")) {
      return [
        mine,
        { id: crypto.randomUUID(), role: "companion", text: "照片还在这一页里。基础手账可以先改字、换图，背景等你想要时再生成。", time },
      ];
    }
    const fallback = persona === "genki" ? "听到了。我们按现在锁好的返程来，不额外加路。" : "我按你刚说的听。已经确认的安排我不会擅自改。";
    return [mine, { id: crypto.randomUUID(), role: "companion", text: fallback, time, photo: undefined }];
  }

  function send(text?: string) {
    const content = (text ?? draft).trim();
    if (!content && !attachment) return;
    if (!live && !content.includes("失败")) {
      const time = nowLabel();
      const mine: ChatMessage = { id: crypto.randomUUID(), role: "user", text: content || "看这张照片", time, photo: attachment };
      const reply: ChatMessage = {
        id: crypto.randomUUID(),
        role: "companion",
        text: "我按当时的记录陪你看。这趟的出行状态不变，也不会再提醒。",
        time,
      };
      setDraft("");
      setAttachment(undefined);
      setTrips((list) => list.map((item) => (item.id === viewing.id ? { ...item, messages: [...item.messages, mine, reply] } : item)));
      return;
    }
    if (content.includes("失败")) {
      setPendingText(content);
      setDraft(content);
      setSendFailed(true);
      return;
    }
    setSendFailed(false);
    setDraft("");
    const photo = attachment;
    setAttachment(undefined);
    setSending(true);
    window.setTimeout(() => {
      setMessages((list) => [...list, ...replyFor(content || "看这张照片", photo)]);
      setSending(false);
    }, 700);
  }

  function setScene(next: QuestScene) {
    setSceneState(next);
    setQuestSkipped(false);
  }

  function updateActivity(id: string, patch: Partial<Activity>) {
    if (viewingId !== currentTripId) return;
    setActivities((list) => list.map((item) => (item.id === id ? { ...item, ...patch } : item)));
  }

  function retrySend() {
    const content = pendingText || draft;
    setSendFailed(false);
    setPendingText("");
    send(content.replace("失败", ""));
  }

  function setPersona(next: PersonaId) {
    setPersonaState(next);
    if (viewingId === currentTripId) push({ id: crypto.randomUUID(), role: "companion", text: greeting(next), time: nowLabel() });
  }

  function openTrip(id: string) {
    setViewingId(id);
    setSearchHint("");
    setPage("overview");
  }

  function returnToCurrent() {
    setViewingId(currentTripId);
    setSearchHint("");
    setPage("companion");
  }

  function createTrip() {
    const id = crypto.randomUUID();
    const created: TripRecord = {
      id,
      title: "还没命名的旅行",
      dates: "日期待定",
      city: "未选择",
      year: 2026,
      phase: "upcoming",
      pinned: false,
      cover: photos.street,
      summary: "这趟还是空白的。正在进行的旅行仍是杭州。",
      places: [],
      notes: [],
      journalTitle: "空白的一页",
      journalText: "",
      companionNote: "",
      photos: [],
      activities: [],
      messages: [{ id: `${id}-hello`, role: "companion", text: "新的一趟先记在这里。杭州那趟仍在进行，我不会把它停掉。", time: "现在" }],
      timeline: [],
    };
    setTrips((list) => [created, ...list]);
    setViewingId(id);
    setPage("overview");
  }

  function togglePin(id: string) {
    setTrips((list) => list.map((item) => (item.id === id ? { ...item, pinned: !item.pinned } : item)));
  }

  function openHit(hit: SearchHit) {
    setViewingId(hit.tripId);
    setSearchHint(`${hit.kind} · ${hit.label}`);
    setPage(hit.kind === "地点" ? "plan" : hit.kind === "笔记" ? "companion" : hit.kind === "手账" ? "journal" : "overview");
  }

  function confirmRelief() {
    if (viewingId !== currentTripId) return;
    setActivities((list) => {
      if (list.some((item) => item.id === "shade")) {
        return list.map((item) => (item.id === "tower" ? { ...item, status: "cancelled" as const } : item));
      }
      const next: Activity[] = [];
      for (const item of list) {
        if (item.id === "tower") {
          next.push({ ...item, status: "cancelled" });
          next.push(reliefActivity);
        } else next.push(item);
      }
      return next;
    });
    setRelief("hidden");
    setShowDiff(false);
    push({
      id: crypto.randomUUID(),
      role: "companion",
      text: "下午改成在断桥附近看树影。少走约 25 分钟，门票 ¥40 不再计入。返程和已到访的记录都还在。",
      time: nowLabel(),
    });
  }

  function keepPlan() {
    if (viewingId !== currentTripId) return;
    setRelief("kept");
    setShowDiff(false);
    push({ id: crypto.randomUUID(), role: "companion", text: "好，下午仍按原来的雷峰塔。你想停的时候再说。", time: nowLabel() });
  }

  const companionNote = live
    ? persona === "genki"
      ? "树影自己会进画面，搭子先不喊你打卡。"
      : "树影自己会进画面。这句话留你的，我只坐在旁边。"
    : viewing.companionNote;

  const value: Store = {
      page,
      setPage,
      currentTripId,
      viewingId,
      live,
      browsingPast,
      tripTitle: viewing.title,
      tripDates: viewing.dates,
      tripCity: viewing.city,
      tripPhase: viewing.phase,
      trips,
      openTrip,
      returnToCurrent,
      createTrip,
      togglePin,
      search: (query) => searchTrips(trips, query, activities.flatMap((item) => [item.place, item.title])),
      openHit,
      searchHint,
      experience,
      persona,
      setPersona,
      activities: shownActivities,
      messages: live ? messages : viewing.messages,
      draft,
      setDraft,
      attachment,
      setAttachment,
      sending,
      sendFailed,
      send,
      retrySend,
      relief: live ? relief : "hidden",
      showDiff,
      setShowDiff,
      confirmRelief,
      keepPlan,
      updateActivity,
      knownCost,
      lodgingPending: true,
      scene,
      setScene,
      questMode,
      setQuestMode,
      questSkipped,
      skipQuest: () => setQuestSkipped(true),
      cafeNote,
      setCafeNote,
      cafeScore,
      setCafeScore,
      cafeSaved,
      saveCafe: () => {
        if (cafeNote.trim()) setCafeSaved(true);
      },
      journalAdded,
      addQuestToJournal: () => {
        setJournalAdded(true);
        setPage("journal");
      },
      lakeTried,
      tryLake: () => setLakeTried(true),
      template,
      setTemplate,
      photoOrder: live ? photoOrder : viewing.photos,
      cyclePhoto: () => setPhotoOrder((list) => [photos.food, list[1], list[2]]),
      movePhoto: (index, direction) =>
        setPhotoOrder((list) => {
          const next = list.slice();
          const target = index + direction;
          if (target < 0 || target >= next.length) return list;
          [next[index], next[target]] = [next[target], next[index]];
          return next;
        }),
      sentence: live ? (showPolished && polished ? polished : sentence) : viewing.journalText,
      setSentence: (value) => {
        setSentenceState(value);
        setSentenceEdited(true);
        setShowPolished(false);
      },
      sentenceEdited,
      polished,
      showPolished,
      polish: () => {
        setPolished("湖边的风很轻，树影落在水面上。这一页就留你原来的意思。");
        setShowPolished(true);
      },
      useOriginal: () => setShowPolished(false),
      usePolished: () => polished && setShowPolished(true),
      bg,
      bgApplied,
      generateBg: (fail) => {
        setBg("loading");
        window.setTimeout(() => setBg(fail ? "failed" : "ready"), 900);
      },
      applyBg: () => {
        if (bg === "ready") setBgApplied(true);
      },
      keepJournal: () => setBg("idle"),
      savedJournal,
      saveJournal: () => setSavedJournal(true),
      preferences: preferences.filter((item) => live || !item.temporary),
      updatePreference: (id, label) => setPreferences((list) => list.map((item) => (item.id === id ? { ...item, label } : item))),
      removePreference: (id) => setPreferences((list) => list.filter((item) => item.id !== id)),
      memories,
      removeMemory: (id) => setMemories((list) => list.filter((item) => item.id !== id)),
      locationOn,
      visionOn,
      memoryOn,
      nudgeOn,
      setToggle: (key, value) => {
        if (key === "locationOn") setLocationOn(value);
        if (key === "visionOn") setVisionOn(value);
        if (key === "memoryOn") setMemoryOn(value);
        if (key === "nudgeOn") setNudgeOn(value);
      },
      companionNote,
  };

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useTrip() {
  const value = useContext(Ctx);
  if (!value) throw new Error("缺少旅行状态");
  return value;
}
