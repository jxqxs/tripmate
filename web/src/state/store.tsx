import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, fetchNotices, login as apiLogin, logout as apiLogout, readJson, restoreSession, type NoticeDoc } from "../api";

async function recordsFetch(path: string) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 8000);
  try {
    return await api(path, { signal: controller.signal });
  } finally {
    window.clearTimeout(timer);
  }
}

function decisionWarning(error: unknown) {
  const code = error instanceof Error ? error.message : "";
  if (code === "PRECONDITION" || code === "VERSION_CONFLICT") return "行程已有新版本，这张改期卡没有提交。请重新说明要改到几点。";
  if (code === "PROPOSAL_EXPIRED") return "这张改期卡已过期，没有提交。请重新预览。";
  if (code === "SOURCE_CHANGED" || code === "ALREADY_ALLOWED") return "来源已变化或已处理，这张手账卡没有提交。请重新预览。";
  if (code === "PENDING_CHANGED") return "卡片刚被另一端更新，这次没有把旧状态写回。请查看刷新后的卡片；若手账已生成，直接查看手账，无需重复提交。";
  if (code === "ALREADY_DECIDED" || code === "IDEMPOTENCY_MISMATCH") return "这张卡已经决定过，或这次请求与之前不一致。";
  if (code === "GRANT_FAILED") return "授权没有提交成功，手账还没有生成，可以再点一次重试。";
  if (code === "BOOK_FAILED") return "已加入素材，手账还没生成。系统不会自动重试，可以点“重试生成手账”。";
  if (code === "PROPOSAL_CLOSED" || code === "PREVIEW_MISMATCH") return "这张卡已失效，没有提交。请重新预览。";
  return "这次决定没有提交成功，请再试一次。";
}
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
import { mapActivities, mapTrip, type ExpenseSummary, type ServerPlan } from "../planMap";
import {
  applyPolish,
  applySplit,
  bindPhotos,
  blankSection,
  blankStory,
  cycleLayout,
  distributePhotos,
  hydrateStory,
  layoutStory,
  originalsOf,
  polishLocal,
  regroupUnlocked,
  sampleStories,
  type ComposeFields,
  type ComposePage,
  type StoryPage,
} from "../composer";
import type {
  Activity,
  BadgeRule,
  BadgeTripGroup,
  BgStatus,
  ChatMessage,
  ItineraryLeg,
  JournalPreview,
  MemoryItem,
  PageId,
  PatchPreview,
  PersonaId,
  Preference,
  QuestMode,
  QuestScene,
  SearchHit,
  TripMoment,
  TripPhase,
  TripRecord,
  TripStoryItem,
} from "../types";

type StoryBook = {
  book_title: string;
  page_count: number;
  pages: { page_id: string; title: string; refs?: string[]; compose: StoryPage }[];
};

export type ComposerBind = {
  snapshot: () => StoryPage;
  exportPng: (scale?: 1 | 2) => Promise<void>;
};

type DirectAction = {
  action: string;
  params?: Record<string, unknown>;
  target?: Record<string, unknown>;
};

interface Store {
  page: PageId;
  setPage: (page: PageId) => void;
  planDrawer: boolean;
  openPlan: () => void;
  closePlan: () => void;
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
  openTripChat: (id: string) => void;
  returnToCurrent: () => void;
  createTrip: () => void;
  tripDraft?: { draft_id: string; city: string; dates: string[]; party_size: number; budget_fen: number; activities: { name: string; day?: number; start: string; place?: string }[] };
  confirmTripDraft: () => Promise<void>;
  newTripMode: boolean;
  startNewTrip: () => void;
  cancelNewTrip: () => void;
  deleteTrip: (id?: string) => Promise<void>;
  suggestions: { name: string; place?: string; day?: number; start?: string; reason?: string; walking_min?: number }[];
  replaceTarget?: { activity_id?: string; name: string; day?: number; start?: string; end?: string };
  selectedSuggestions: string[];
  toggleSuggestion: (name: string) => void;
  toggleAllSuggestions: () => void;
  applySuggestions: () => void;
  refreshSuggestions: () => void;
  dismissSuggestions: () => void;
  chatThreads: { thread_id: string; message_count: number; last_text: string; created_at: string }[];
  openThread: (threadId: string, tripId?: string) => Promise<void>;
  fetchTripHistory: (
    tripId: string | null,
    threadId?: string,
    beforeSeq?: number,
    limit?: number,
  ) => Promise<{
    thread_id: string;
    messages: ChatMessage[];
    threads: { thread_id: string; message_count: number; last_text: string; created_at: string }[];
    has_more: boolean;
    oldest_seq?: number;
  }>;
  historyHasMore: boolean;
  loadOlderHistory: () => Promise<void>;
  historyOpen: boolean;
  setHistoryOpen: (open: boolean) => void;
  saveManualTrip: (body: { city: string; dates: string[]; party_size: number; budget_fen: number; activities: { name: string; place?: string; day: number; start: string }[] }) => Promise<void>;
  surfaceState: "loading" | "empty" | "ready" | "error";
  journalState: "loading" | "empty" | "ready" | "error";
  recordsState: "loading" | "empty" | "ready" | "error";
  reloadJournal: () => Promise<void>;
  awardToast: string;
  dismissAward: () => void;
  undoAsk?: { journal_id: string; revision: number };
  confirmUndo: () => Promise<void>;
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
  send: (text?: string, directAction?: DirectAction | null) => void;
  retrySend: () => void;
  relief: "hidden" | "open" | "kept";
  updateActivity: (id: string, patch: Partial<Activity>) => void;
  showDiff: boolean;
  setShowDiff: (open: boolean) => void;
  confirmRelief: () => void;
  keepPlan: () => void;
  knownCost: number;
  expenseSummary: ExpenseSummary | null;
  addExpense: (title: string, amountYuan: number, category?: string) => Promise<void>;
  deleteExpense: (expenseId: string) => Promise<void>;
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
  mediaIds: string[];
  cyclePhoto: () => void;
  movePhoto: (index: number, direction: -1 | 1) => void;
  addPhotos: (files: File[]) => Promise<void>;
  replacePhotos: (files: File[]) => Promise<void>;
  startNextPage: () => void;
  sentence: string;
  setSentence: (value: string) => void;
  sentenceEdited: boolean;
  polished?: string;
  showPolished: boolean;
  polishCandidates: string[];
  polishIndex: number;
  polishBusy: boolean;
  polish: (fromCurrent?: boolean) => void | Promise<void>;
  selectPolish: (index: number) => void;
  useOriginal: () => void;
  usePolished: () => void;
  composeFields?: ComposeFields;
  sheetKey: number;
  bindComposer: (api: ComposerBind | null) => void;
  flushCompose: () => void;
  noteJournal: (message: string) => void;
  story: StoryPage;
  activeSectionId: string;
  setActiveSectionId: (id: string) => void;
  patchStory: (page: StoryPage) => void;
  addSection: () => void;
  removeSection: (id: string) => void;
  updateSection: (id: string, patch: Partial<StoryPage["sections"][number]>) => void;
  mergeSection: (id: string) => void;
  lockSection: (id: string) => void;
  cycleSectionLayout: (id: string) => void;
  bindSectionPhotos: (id: string, photoIds: string[]) => void;
  regroupUnlocked: () => void;
  splitStory: () => void | Promise<void>;
  polishSection: (id: string) => void | Promise<void>;
  loadSample: (name: string) => void;
  splitBusy: boolean;
  bg: BgStatus;
  bgApplied: boolean;
  visualFamily: string;
  setVisualFamily: (family: string) => void;
  generateBg: (fail?: boolean) => void | Promise<void>;
  applyBg: () => void | Promise<void>;
  keepJournal: () => void;
  savedJournal: boolean;
  saveJournal: () => void;
  previewUrl?: string;
  previewBusy: boolean;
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
  connected: boolean;
  booting: boolean;
  demoMode: boolean;
  notice: NoticeDoc | null;
  apiError: string;
  journalId?: string;
  journalRevision: number;
  exportWarning: string;
  dismissWarning: () => void;
  planRevision: number;
  planDates: string[];
  itineraryLegs: ItineraryLeg[];
  pendingProposal?: { id: string; preview_ref: string; base_revision: number; summary: string };
  pendingJournal?: { id: string; summary: string; grant_done?: boolean; book_failed?: { code?: string; retryable?: boolean; auto_retry?: boolean; recovery?: string; message?: string } | boolean; status?: string };
  signIn: (username: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  enterDemo: () => void;
  seedSample: () => Promise<void>;
  proposeCancel: (activityId: string) => Promise<void>;
  confirmProposal: () => Promise<void>;
  keepProposal: () => Promise<void>;
  confirmJournalCard: () => Promise<void>;
  rejectJournalCard: () => Promise<void>;
  exportJournal: (scale?: 1 | 2) => Promise<void>;
  book: StoryBook | null;
  bookIndex: number;
  generateBusy: boolean;
  generateBook: () => Promise<void>;
  setBookPage: (index: number) => void;
  openFragment: (fragment?: { journal_id?: string; revision?: number; page_id?: string; section_id?: string } | null) => Promise<boolean>;
  moveBookPage: (direction: number) => Promise<void>;
  deleteBookPage: () => Promise<void>;
  patchPreview?: PatchPreview;
  journalPreview?: JournalPreview;
  confirmPatch: () => Promise<void>;
  dismissPatch: () => void;
  recordedHint: string;
  undoRecord: () => Promise<void>;
  captureOn: boolean;
  setCaptureOn: (enabled: boolean) => Promise<void>;
  loadCapture: () => Promise<void>;
  factPreview?: { trip_id: string; moment_id: string; before: string; after: string };
  confirmFact: () => Promise<void>;
  dismissFact: () => void;
  questAsk?: { action: "complete" | "join"; quest_id: string; prompt: string };
  setQuestAsk: (ask?: { action: "complete" | "join"; quest_id: string; prompt: string }) => void;
  confirmQuestAsk: () => Promise<void>;
  dismissQuestAsk: () => void;
  liveQuest?: { quest_id: string; prompt: string; minutes: number; extra_cost_fen: number; theme: string; scene: string; state: string };
  loadLiveQuest: () => Promise<void>;
  acceptLiveQuest: () => Promise<void>;
  skipLiveQuest: () => Promise<void>;
  badges: BadgeRule[];
  badgeEarned: number;
  loadBadges: () => Promise<void>;
  tripRecords: TripStoryItem[];
  loadRecords: () => Promise<void>;
  recordTripId: string;
  recordBadgeId: string;
  badgeTrips: BadgeTripGroup[];
  pickRecordTrip: (id: string) => void;
  openBadgeSources: (badgeId: string) => void;
  clearBadgeSources: () => void;
  joinRecord: (questId: string, text: string) => Promise<void>;
  revokeRecord: (questId: string) => Promise<void>;
  correctRecord: (momentId: string, before: string, after: string) => Promise<void>;
  previewForget: (questId: string) => Promise<{ id: string; journals: { title: string }[]; badges: { title: string; before: string; after: string }[] }>;
  confirmForget: (questId: string) => Promise<void>;
  undoPatch: () => Promise<void>;
  tripMoments: { id: string; quote?: string; summary?: string }[];
  loadMoments: () => Promise<void>;
}

const Ctx = createContext<Store | null>(null);

function nowLabel() {
  const date = new Date();
  return `${date.getHours()}:${String(date.getMinutes()).padStart(2, "0")}`;
}

export function TripProvider({ children }: { children: ReactNode }) {
  const [page, setPageState] = useState<PageId>("companion");
  const [planDrawer, setPlanDrawer] = useState(false);

  function setPage(next: PageId) {
    if (next === "plan") {
      setPlanDrawer(true);
      return;
    }
    setPlanDrawer(false);
    setPageState(next);
  }

  function openPlan() {
    setPlanDrawer(true);
  }

  function closePlan() {
    setPlanDrawer(false);
  }
  const [connected, setConnected] = useState(false);
  const [booting, setBooting] = useState(true);
  const [demoMode, setDemoMode] = useState(false);
  const [notice, setNotice] = useState<NoticeDoc | null>(null);
  const [apiError, setApiError] = useState("");
  const [journalId, setJournalId] = useState<string>();
  const [journalRevision, setJournalRevision] = useState(0);
  const [book, setBook] = useState<StoryBook | null>(null);
  const [bookIndex, setBookIndex] = useState(0);
  const [generateBusy, setGenerateBusy] = useState(false);
  const [patchPreview, setPatchPreview] = useState<PatchPreview>();
  const [journalPreview, setJournalPreview] = useState<JournalPreview>();
  const [recordedHint, setRecordedHint] = useState("");
  const [captureOn, setCaptureState] = useState(true);
  const [factPreview, setFactPreview] = useState<Store["factPreview"]>();
  const [questAsk, setQuestAsk] = useState<Store["questAsk"]>();
  const [liveQuest, setLiveQuest] = useState<Store["liveQuest"]>();
  const [badges, setBadges] = useState<BadgeRule[]>([]);
  const [badgeEarned, setBadgeEarned] = useState(0);
  const [tripRecords, setTripRecords] = useState<TripStoryItem[]>([]);
  const [recordTripId, setRecordTripId] = useState("");
  const [recordBadgeId, setRecordBadgeId] = useState("");
  const [badgeTrips, setBadgeTrips] = useState<BadgeTripGroup[]>([]);
  const [tripMoments, setTripMoments] = useState<{ id: string; quote?: string; summary?: string }[]>([]);
  const [exportWarning, setExportWarning] = useState("");
  const [planRevision, setPlanRevision] = useState(0);
  const [planDates, setPlanDates] = useState<string[]>([]);
  const [expenseSummary, setExpenseSummary] = useState<ExpenseSummary | null>(null);
  const [itineraryLegs, setItineraryLegs] = useState<ItineraryLeg[]>([]);
  const [pendingProposal, setPendingProposal] = useState<Store["pendingProposal"]>();
  const [pendingJournal, setPendingJournal] = useState<Store["pendingJournal"]>();
  const threadRef = useRef<string>("");
  const [tripDraft, setTripDraft] = useState<Store["tripDraft"]>();
  const [newTripMode, setNewTripMode] = useState(false);
  const newTripModeRef = useRef(false);
  const [suggestions, setSuggestions] = useState<Store["suggestions"]>([]);
  const [replaceTarget, setReplaceTarget] = useState<Store["replaceTarget"]>();
  const [selectedSuggestions, setSelectedSuggestions] = useState<string[]>([]);
  const pendingDirectActionRef = useRef<DirectAction | null>(null);
  const [chatThreads, setChatThreads] = useState<Store["chatThreads"]>([]);
  const [historyHasMore, setHistoryHasMore] = useState(false);
  const [historyOldestSeq, setHistoryOldestSeq] = useState<number | undefined>(undefined);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [surfaceState, setSurfaceState] = useState<Store["surfaceState"]>("ready");
  const [journalState, setJournalState] = useState<Store["journalState"]>("empty");
  const [recordsState, setRecordsState] = useState<Store["recordsState"]>("empty");
  const [awardToast, setAwardToast] = useState("");
  const [undoAsk, setUndoAsk] = useState<Store["undoAsk"]>();
  const [currentTripId, setCurrentTripId] = useState("hangzhou");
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
  const [questMode, setQuestModeState] = useState<QuestMode>(() => {
    const saved = window.localStorage.getItem("tm_quest_mode");
    return saved === "game" || saved === "light" || saved === "natural" ? saved : "natural";
  });
  const setQuestMode = (mode: QuestMode) => {
    window.localStorage.setItem("tm_quest_mode", mode);
    setQuestModeState(mode);
  };
  const [questSkipped, setQuestSkipped] = useState(false);
  const [cafeNote, setCafeNote] = useState("");
  const [cafeScore, setCafeScore] = useState(0);
  const [cafeSaved, setCafeSaved] = useState(false);
  const [journalAdded, setJournalAdded] = useState(false);
  const [lakeTried, setLakeTried] = useState(false);
  const [template, setTemplate] = useState<Store["template"]>("paper");
  const [photoOrder, setPhotoOrder] = useState([photos.lake, photos.street, photos.coffee]);
  const [mediaIds, setMediaIds] = useState<string[]>([]);
  const [sentence, setSentenceState] = useState("坐在湖边看树影，风很轻。");
  const [story, setStory] = useState<StoryPage>(() =>
    layoutStory({
      ...blankStory("herb"),
      place: "杭州",
      sections: [{ ...blankSection("坐在湖边看树影，风很轻。"), photoIds: [photos.lake], importance: "primary" }],
    }),
  );
  const [activeSectionId, setActiveSectionId] = useState(() => story.sections[0]?.id || "");
  const [splitBusy, setSplitBusy] = useState(false);
  const [sentenceEdited, setSentenceEdited] = useState(false);
  const [polished, setPolished] = useState<string>();
  const [showPolished, setShowPolished] = useState(false);
  const [polishCandidates, setPolishCandidates] = useState<string[]>([]);
  const [polishIndex, setPolishIndex] = useState(0);
  const [polishBusy, setPolishBusy] = useState(false);
  const [bg, setBg] = useState<BgStatus>("idle");
  const [bgApplied, setBgApplied] = useState(false);
  const [, setArtJobId] = useState<string>();
  const [visualFamily, setVisualFamily] = useState("随心生成");
  const [savedJournal, setSavedJournal] = useState(false);
  const [previewUrl, setPreviewUrl] = useState<string>();
  const [previewBusy, setPreviewBusy] = useState(false);
  const previewRef = useRef<string | undefined>(undefined);
  const persistSeq = useRef(0);
  const journalRevisionRef = useRef(0);
  const lastSavedJournalRef = useRef("");
  const journalDirtyRef = useRef(false);
  const journalIdRef = useRef<string | undefined>(undefined);
  const artAppliedRef = useRef(false);
  const generatingRef = useRef(false);
  const lastArtAssetRef = useRef<string | undefined>(undefined);
  const lastArtJobRef = useRef<string | undefined>(undefined);
  const sessionEpochRef = useRef(0);
  const composerBind = useRef<ComposerBind | null>(null);
  const storyRef = useRef(story);
  storyRef.current = story;
  const bookRef = useRef<StoryBook | null>(book);
  bookRef.current = book;
  const pendingJump = useRef<{ page_id: string; section_id: string } | null>(null);
  const [composeFields, setComposeFields] = useState<ComposeFields>();
  const [sheetKey, setSheetKey] = useState(0);
  const [preferences, setPreferences] = useState<Preference[]>(initialPreferences.filter((item) => !item.temporary));
  const [memories, setMemories] = useState<MemoryItem[]>(initialMemories);
  const [locationOn, setLocationOn] = useState(false);
  const [visionOn, setVisionOn] = useState(false);
  const [memoryOn, setMemoryOn] = useState(false);
  const [nudgeOn, setNudgeOn] = useState(false);

  const viewing = trips.find((item) => item.id === viewingId) ?? trips[0] ?? {
    id: "",
    title: "还没有旅行",
    dates: "日期待定",
    city: "未选择",
    year: new Date().getFullYear(),
    phase: "upcoming" as const,
    pinned: false,
    cover: "",
    summary: "先新建一趟旅行。",
    places: [],
    notes: [],
    journalTitle: "",
    journalText: "",
    companionNote: "",
    photos: [],
    activities: [],
    messages: [],
    timeline: [],
  };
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

  function historyMessages(items: { seq: number; role: string; text: string; created_at?: string }[]): ChatMessage[] {
    return (items || [])
      .filter((item) => item && typeof item.text === "string")
      .map((item) => ({
        id: `${item.seq}-${item.created_at || ""}`,
        role: item.role === "user" ? ("user" as const) : ("companion" as const),
        text: item.text,
        time: item.created_at
          ? new Date(item.created_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false })
          : "",
      }));
  }

  async function fetchTripHistory(tripId: string | null, threadId?: string, beforeSeq?: number, limit?: number) {
    if (!connected) {
      return { thread_id: "", messages: [] as ChatMessage[], threads: [] as Store["chatThreads"], has_more: false, oldest_seq: undefined };
    }
    const params = new URLSearchParams();
    if (tripId) params.set("trip_id", tripId);
    if (threadId) params.set("thread_id", threadId);
    if (beforeSeq !== undefined) params.set("before_seq", String(beforeSeq));
    if (limit) params.set("limit", String(limit));
    const query = params.toString() ? `?${params.toString()}` : "";
    const body = await readJson<{
      thread_id?: string;
      messages?: { seq: number; role: string; text: string; created_at?: string }[];
      threads?: { thread_id: string; message_count: number; last_text: string; created_at: string }[];
      has_more?: boolean;
      oldest_seq?: number | null;
    }>(await api(`/api/v1/chat/history${query}`));
    return {
      thread_id: body.thread_id || "",
      messages: historyMessages(body.messages || []),
      threads: body.threads || [],
      has_more: Boolean(body.has_more),
      oldest_seq: typeof body.oldest_seq === "number" ? body.oldest_seq : undefined,
    };
  }

  async function loadChatHistory(tripId: string | null, epoch = sessionEpochRef.current) {
    if (!connected) return;
    threadRef.current = "";
    setHistoryHasMore(false);
    setHistoryOldestSeq(undefined);
    try {
      const body = await fetchTripHistory(tripId, undefined, undefined, 100);
      if (sessionEpochRef.current !== epoch) return;
      threadRef.current = body.thread_id || "";
      setChatThreads(body.threads || []);
      setMessages(body.messages || []);
      setHistoryHasMore(body.has_more);
      setHistoryOldestSeq(body.oldest_seq);
    } catch {
      if (sessionEpochRef.current !== epoch) return;
    }
  }

  async function loadOlderHistory() {
    if (!connected || !historyHasMore || historyOldestSeq === undefined || !threadRef.current) return;
    const epoch = sessionEpochRef.current;
    try {
      const body = await fetchTripHistory(newTripModeRef.current ? null : currentTripId || null, threadRef.current, historyOldestSeq, 100);
      if (sessionEpochRef.current !== epoch || body.thread_id !== threadRef.current) return;
      setMessages((list) => {
        const seen = new Set(list.map((item) => item.id));
        return [...body.messages.filter((item) => !seen.has(item.id)), ...list];
      });
      setHistoryHasMore(body.has_more);
      setHistoryOldestSeq(body.oldest_seq);
    } catch {
      /* 读取更早记录失败时保持当前内容 */
    }
  }

  function send(text?: string, directAction?: DirectAction | null) {
    const content = (text ?? draft).trim();
    if (!content && !attachment) return;
    if (connected) {
      const attached = attachment;
      const outgoing = content || (attached ? "看这张照片" : "");
      if (!outgoing) return;
      if (!directAction) pendingDirectActionRef.current = null;
      const turnTripId = newTripModeRef.current ? null : currentTripId || null;
      setSendFailed(false);
      setDraft("");
      setAttachment(undefined);
      setSending(true);
      const time = nowLabel();
      const mine: ChatMessage = { id: crypto.randomUUID(), role: "user", text: outgoing, time, photo: attached };
      const epoch = sessionEpochRef.current;
      setMessages((list) => [...list, mine]);
      void (async () => {
        try {
          let mediaIds: string[] | undefined;
          if (attached) {
            try {
              const blob = await (await fetch(attached)).blob();
              const form = new FormData();
              const ext = blob.type.includes("png") ? "png" : blob.type.includes("webp") ? "webp" : "jpg";
              form.append("files", blob, `chat-${Date.now()}.${ext}`);
              if (turnTripId) form.append("trip_id", turnTripId);
              const uploaded = await readJson<{ items: { media_id: string; status: string }[] }>(
                await api("/api/v1/media", { method: "POST", body: form }),
              );
              const ok = uploaded.items.find((item) => item.status === "ok");
              if (ok) mediaIds = [ok.media_id];
            } catch {
              /* 图片没传上去时仍继续发送文字 */
            }
          }
          const result = await readJson<{
            text: string;
            photos?: { media_id?: string; url?: string; caption?: string; recorded?: boolean }[];
            thread_id?: string;
            action?: string;
            journal_card?: { card_id: string; summary: string; grant_done?: boolean; book_failed?: { code?: string; retryable?: boolean; auto_retry?: boolean; recovery?: string; message?: string } | boolean; status?: string; sources?: { alias?: string; source?: string; version?: string }[] };
            needs_confirm?: boolean;
            route_details?: { headline?: string; why?: string; read_only?: boolean; plan_changed?: boolean };
            root_run_id?: string;
            trip_draft?: Store["tripDraft"];
            trip_id?: string;
            suggestions?: { name: string; place?: string; day?: number; start?: string; reason?: string; walking_min?: number }[];
            replace_target?: { activity_id?: string; name: string; day?: number; start?: string; end?: string } | null;
            revision?: number;
            journal?: { journal_id?: string; revision?: number; book?: StoryBook; items?: { quote: string }[]; moments?: { quote?: string; summary?: string }[]; moment_id?: string; before?: string; after?: string; error?: string } & Partial<PatchPreview>;
            proposal?: { proposal_id: string; preview_ref: string; base_revision: number; summary: string };
            quest?: { quest_id: string; prompt?: string; awards?: { id?: string; title?: string; rule_id?: string }[] };
            awards?: { id?: string; title?: string; rule_id?: string }[];
            summary?: ExpenseSummary;
            expense?: Record<string, unknown>;
          }>(
            await api("/api/v1/turns", {
              method: "POST",
              body: JSON.stringify({
                text: content,
                persona,
                trip_id: turnTripId,
                thread_id: threadRef.current || null,
                direct_action: directAction || undefined,
                media_ids: mediaIds,
              }),
            }),
          );
          pendingDirectActionRef.current = null;
          if (sessionEpochRef.current !== epoch) return;
          if (result.thread_id) threadRef.current = result.thread_id;
          setMessages((list) => [
            ...list,
            {
              id: crypto.randomUUID(),
              role: "companion",
              text: result.text,
              time: nowLabel(),
              photos: (result.photos || []).map((item) => item.url || "").filter(Boolean),
              details: result.route_details ? { route: result.route_details } : undefined,
            },
          ]);
          setSuggestions(Array.isArray(result.suggestions) ? result.suggestions : []);
          setReplaceTarget(result.replace_target && typeof result.replace_target === "object" ? result.replace_target : undefined);
          if (result.action === "trip.ask" || result.action === "trip.draft") {
            if (!newTripModeRef.current) {
              newTripModeRef.current = true;
              setNewTripMode(true);
            }
          }
          if (result.journal_card?.card_id) {
            setPendingJournal({
              id: result.journal_card.card_id,
              summary: result.journal_card.summary,
              grant_done: result.journal_card.grant_done,
              book_failed: result.journal_card.book_failed,
              status: result.journal_card.status,
            });
          }
          if (result.trip_draft) {
            setTripDraft(result.trip_draft);
          }
          if (result.action === "trip.confirm" && result.trip_id) {
            newTripModeRef.current = false;
            setNewTripMode(false);
            setTripDraft(undefined);
            setSuggestions([]);
            await refreshTrips(result.trip_id, epoch);
          }
          if (result.action === "plan.accept") {
            setPendingProposal(undefined);
            setShowDiff(false);
            setSuggestions([]);
            const targetTrip = result.trip_id || currentTripId;
            if (targetTrip) await refreshTrips(targetTrip, epoch);
          }
          if (result.action === "plan.dismiss") {
            setPendingProposal(undefined);
            setShowDiff(false);
            setSuggestions([]);
            if (currentTripId) void loadPendingCards(currentTripId, epoch);
          }
          if (result.action === "chat" && (result.trip_draft === null || (newTripModeRef.current && /先不新建|先不保存|取消/.test(result.text || "")))) {
            newTripModeRef.current = false;
            setNewTripMode(false);
            setTripDraft(undefined);
            setSuggestions([]);
            if (currentTripId) void loadChatHistory(currentTripId, epoch);
          }
          if (result.action === "journal.preview" && Array.isArray(result.journal?.moments) && result.journal.moments.length) {
            setJournalPreview({ journal_id: result.journal.journal_id, revision: result.journal.revision, moments: result.journal.moments });
          }
          if (result.action === "journal.generate" && result.journal?.book) {
            setJournalPreview(undefined);
            setPendingJournal(undefined);
          }
          if (result.action === "journal.record" && result.journal?.items?.length) {
            setRecordedHint(`已记下：${result.journal.items.map((item) => item.quote).join(" ")}`);
          }
          if (result.action === "journal.omit") {
            void loadRecords();
            if (currentTripId) void loadExistingBook(currentTripId, epoch);
          }
          if ((result.action === "journal.generate" || result.action === "journal.delete_page") && result.journal?.book) {
            applyBook(result.journal.book, result.journal.journal_id);
            setJournalState("ready");
            setRecordedHint("");
          }
          if (result.summary && typeof result.summary === "object" && "spent_fen" in result.summary) {
            setExpenseSummary(result.summary as ExpenseSummary);
          }
          if (typeof result.action === "string" && result.action.startsWith("expense.") && currentTripId) {
            void loadExpenses(currentTripId, epoch);
          }
          if ((result.action === "journal.patch" || result.action === "plan.patch.mixed") && result.journal?.before && result.journal.after) {
            setPatchPreview(result.journal as PatchPreview);
          }
          if (result.action === "journal.undo" && result.needs_confirm && result.journal?.journal_id) {
            setUndoAsk({ journal_id: result.journal.journal_id, revision: result.journal.revision || 1 });
          } else if (result.action === "journal.undo" && result.journal?.book) {
            applyBook(result.journal.book, result.journal.journal_id);
            setRecordedHint("已撤销上次手账修改");
          }
          if (result.action === "journal.correct" && result.journal?.moment_id && result.journal.before && result.journal.after) {
            setFactPreview({ trip_id: currentTripId, moment_id: result.journal.moment_id, before: result.journal.before, after: result.journal.after });
          }
          if (result.action === "journal.decide") {
            setPatchPreview(undefined);
            setPendingProposal(undefined);
            setShowDiff(false);
            if (currentTripId) {
              void loadPlan(currentTripId, epoch);
              void loadExistingBook(currentTripId, epoch);
              void loadPendingCards(currentTripId, epoch);
            }
          }
          if ((result.action === "plan.propose" || result.action === "plan.patch.mixed") && result.proposal) {
            setPendingProposal({
              id: result.proposal.proposal_id,
              preview_ref: result.proposal.preview_ref,
              base_revision: result.proposal.base_revision,
              summary: result.proposal.summary,
            });
            setShowDiff(true);
            // 两张卡同时出现时保持抽屉收起，让两项待确认内容和独立操作直接可见。
            if (result.journal_card?.card_id) closePlan();
            else openPlan();
          }
          if (result.awards?.length) noteAward(result.awards);
          else if (result.quest?.awards?.length) noteAward(result.quest.awards);
          void loadLiveQuest();
          void loadBadges();
          void loadRecords();
          if (currentTripId) void loadExistingBook(currentTripId, epoch);
          if (result.needs_confirm && (result.action === "quest.complete" || result.action === "quest.join_journal") && result.quest?.quest_id) {
            setQuestAsk({
              action: result.action === "quest.complete" ? "complete" : "join",
              quest_id: result.quest.quest_id,
              prompt: result.quest.prompt || "这次奇遇",
            });
          }
          if ((result.action === "plan.propose" || result.action === "plan.patch.mixed" || result.action === "plan.ask.mixed") && result.journal?.adoptable) {
            setPatchPreview(result.journal as PatchPreview);
          }
        } catch {
          if (sessionEpochRef.current !== epoch) return;
          pendingDirectActionRef.current = directAction || null;
          setSendFailed(true);
          setPendingText(content);
        } finally {
          if (sessionEpochRef.current === epoch) setSending(false);
        }
      })();
      return;
    }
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
    const action = pendingDirectActionRef.current;
    pendingDirectActionRef.current = null;
    setSendFailed(false);
    setPendingText("");
    send(content.replace("失败", ""), action);
  }

  function setPersona(next: PersonaId) {
    setPersonaState(next);
    if (viewingId === currentTripId) push({ id: crypto.randomUUID(), role: "companion", text: greeting(next), time: nowLabel() });
  }

  function openTrip(id: string) {
    setViewingId(id);
    setSearchHint("");
    setPage("overview");
    newTripModeRef.current = false;
    setNewTripMode(false);
    threadRef.current = "";
    setSuggestions([]);
    setMessages(initialMessages("gentle"));
    setPendingProposal(undefined);
    setPatchPreview(undefined);
    setJournalPreview(undefined);
    setShowDiff(false);
    setRecordedHint("");
    setFactPreview(undefined);
    setQuestAsk(undefined);
    setLiveQuest(undefined);
    if (connected) {
      setCurrentTripId(id);
      void loadPlan(id);
      void loadExistingBook(id);
      void loadPendingCards(id);
      void loadChatHistory(id);
      void loadLiveQuest();
    }
  }

  function openTripChat(id: string) {
    openTrip(id);
    setPage("companion");
  }

  function returnToCurrent() {
    setViewingId(currentTripId);
    setSearchHint("");
    setPage("companion");
  }

  function createTrip() {
    if (connected) {
      setPage("companion");
      return;
    }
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

  async function acceptPendingProposal() {
    if (!pendingProposal) return;
    try {
      await readJson(
        await api(`/api/v1/proposals/${pendingProposal.id}/decisions`, {
          method: "POST",
          headers: { "If-Match": `"${pendingProposal.base_revision}"` },
          body: JSON.stringify({
            decision: "accept",
            base_revision: pendingProposal.base_revision,
            preview_ref: pendingProposal.preview_ref,
          }),
        }),
      );
      setExportWarning("");
    } catch (error) {
      setExportWarning(decisionWarning(error));
      setPendingProposal(undefined);
      setShowDiff(false);
      if (currentTripId) await loadPendingCards(currentTripId);
      return;
    }
    setPendingProposal(undefined);
    setShowDiff(false);
    await refreshTrips(currentTripId);
  }

  function confirmRelief() {
    if (connected) {
      void acceptPendingProposal();
      return;
    }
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

  function clearAccountSurface() {
    setMessages([]);
    setRecordedHint("");
    setPatchPreview(undefined);
    setFactPreview(undefined);
    setQuestAsk(undefined);
    setPendingProposal(undefined);
    setPendingJournal(undefined);
    setJournalPreview(undefined);
    setShowDiff(false);
    threadRef.current = "";
    setPreferences([]);
    setMemories([]);
    setLiveQuest(undefined);
    setTripRecords([]);
    setBadgeTrips([]);
    setTripMoments([]);
    setBadges([]);
    setBadgeEarned(0);
    setRecordTripId("");
    setRecordBadgeId("");
    setDraft("");
    setSendFailed(false);
    setPendingText("");
    setSending(false);
    setPlanDrawer(false);
    setBook(null);
    setBookIndex(0);
    setCaptureState(true);
    setTripDraft(undefined);
    newTripModeRef.current = false;
    setNewTripMode(false);
    setSuggestions([]);
    setChatThreads([]);
    setHistoryHasMore(false);
    setHistoryOldestSeq(undefined);
    setHistoryOpen(false);
    setUndoAsk(undefined);
    setAwardToast("");
    setJournalState("empty");
    setRecordsState("empty");
  }

  function restoreDemoSurface() {
    setTrips(catalog);
    setCurrentTripId("hangzhou");
    setViewingId("hangzhou");
    setActivities(initialActivities);
    setPlanDates([]);
    setItineraryLegs([]);
    setMessages(initialMessages("gentle"));
    setPreferences(initialPreferences.filter((item) => !item.temporary));
    setMemories(initialMemories);
    setRecordedHint("");
    setPatchPreview(undefined);
    setJournalPreview(undefined);
    setPendingProposal(undefined);
    setBook(null);
    newTripModeRef.current = false;
    setNewTripMode(false);
    setSuggestions([]);
    setChatThreads([]);
    setHistoryHasMore(false);
    setHistoryOldestSeq(undefined);
    setHistoryOpen(false);
  }

  async function loadItineraryLegs(tripId: string, epoch = sessionEpochRef.current) {
    try {
      const response = await api(`/api/v1/trips/${tripId}/legs`);
      if (sessionEpochRef.current !== epoch) return;
      if (!response.ok) {
        setItineraryLegs([]);
        return;
      }
      const data = await readJson<{ legs?: ItineraryLeg[] }>(response);
      if (sessionEpochRef.current !== epoch) return;
      setItineraryLegs(Array.isArray(data.legs) ? data.legs : []);
    } catch {
      if (sessionEpochRef.current === epoch) setItineraryLegs([]);
    }
  }

  async function loadExpenses(tripId: string, epoch = sessionEpochRef.current) {
    try {
      const response = await api(`/api/v1/trips/${tripId}/expenses`);
      if (sessionEpochRef.current !== epoch) return;
      if (!response.ok) {
        setExpenseSummary(null);
        return;
      }
      const body = await readJson<{ summary?: ExpenseSummary }>(response);
      if (sessionEpochRef.current !== epoch) return;
      setExpenseSummary(body.summary || null);
    } catch {
      if (sessionEpochRef.current === epoch) setExpenseSummary(null);
    }
  }

  async function addExpense(title: string, amountYuan: number, category = "其他") {
    if (!connected || !currentTripId || !Number.isFinite(amountYuan) || amountYuan <= 0) return;
    await readJson(
      await api(`/api/v1/trips/${currentTripId}/expenses`, {
        method: "POST",
        body: JSON.stringify({ amount_fen: Math.round(amountYuan * 100), title: title.trim() || "一笔支出", category }),
      }),
    );
    await loadExpenses(currentTripId);
  }

  async function deleteExpense(expenseId: string) {
    if (!connected || !currentTripId) return;
    const body = await readJson<{ summary?: ExpenseSummary }>(
      await api(`/api/v1/trips/${currentTripId}/expenses/${expenseId}`, { method: "DELETE" }),
    );
    if (body.summary) setExpenseSummary(body.summary);
    else await loadExpenses(currentTripId);
  }

  async function loadPlan(tripId: string, epoch = sessionEpochRef.current) {
    const response = await api(`/api/v1/trips/${tripId}/plan`);
    if (sessionEpochRef.current !== epoch) return null;
    if (response.status === 404) {
      setPlanRevision(0);
      setPlanDates([]);
      setItineraryLegs([]);
      setActivities([]);
      void loadExpenses(tripId, epoch);
      return null;
    }
    const plan = await readJson<ServerPlan>(response);
    if (sessionEpochRef.current !== epoch) return null;
    setPlanRevision(plan.revision);
    setPlanDates(Array.isArray(plan.plan.dates) ? plan.plan.dates : []);
    setActivities(mapActivities(plan));
    void loadItineraryLegs(tripId, epoch);
    void loadExpenses(tripId, epoch);
    return plan;
  }

  async function refreshTrips(preferred?: string, epoch = sessionEpochRef.current) {
    const body = await readJson<{ trips: { trip_id: string; title: string; status: string; city?: string; dates?: string[]; created_at?: string }[] }>(await api("/api/v1/trips"));
    if (sessionEpochRef.current !== epoch) return;
    const rows = body.trips;
    if (!rows.length) {
      setTrips([]);
      setCurrentTripId("");
      setViewingId("");
      setActivities([]);
      setPlanDates([]);
      setItineraryLegs([]);
      setExpenseSummary(null);
      setBook(null);
      setJournalState("empty");
      setSurfaceState("empty");
      await loadChatHistory(null, epoch);
      return;
    }
    const chosen = preferred && rows.some((row) => row.trip_id === preferred) ? preferred : rows[rows.length - 1].trip_id;
    const plan = await loadPlan(chosen, epoch);
    if (sessionEpochRef.current !== epoch) return;
    const mapped = rows.map((row) => mapTrip(row, row.trip_id === chosen ? plan : null));
    setTrips(mapped);
    setCurrentTripId(chosen);
    setViewingId(chosen);
    setSurfaceState("ready");
    await loadExistingBook(chosen, epoch);
    await loadPendingCards(chosen, epoch);
    await loadChatHistory(chosen, epoch);
  }

  function noteAward(awards: { id?: string; title?: string; rule_id?: string }[]) {
    const fresh = awards.filter((item) => item.title || item.rule_id);
    if (!fresh.length) return;
    setAwardToast(fresh.map((item) => item.title || "新成就").join("、"));
  }

  async function loadExistingBook(tripId: string, epoch = sessionEpochRef.current) {
    setJournalState("loading");
    try {
      const response = await api(`/api/v1/trips/${tripId}/journal`);
      if (sessionEpochRef.current !== epoch) return null;
      if (response.status === 404) {
        setBook(null);
        bookRef.current = null;
        setJournalId(undefined);
        journalIdRef.current = undefined;
        setJournalState("empty");
        return null;
      }
      const saved = await readJson<{ journal_id: string; revision: number; book?: StoryBook }>(response);
      if (sessionEpochRef.current !== epoch) return null;
      if (saved.book) {
        journalRevisionRef.current = saved.revision;
        setJournalRevision(saved.revision);
        applyBook(saved.book, saved.journal_id);
        lastSavedJournalRef.current = JSON.stringify(saved.book);
        journalDirtyRef.current = false;
        setJournalState("ready");
        return saved.book;
      }
      setBook(null);
      bookRef.current = null;
      setJournalState("empty");
      return null;
    } catch {
      if (sessionEpochRef.current !== epoch) return null;
      setJournalState("error");
      return null;
    }
  }

  function showFragment(next: StoryBook, pageId: string, sectionId: string) {
    const index = next.pages.findIndex((page) => page.page_id === pageId);
    if (index < 0) return false;
    const compose = next.pages[index]?.compose;
    setBook(next);
    bookRef.current = next;
    setBookIndex(index);
    if (compose?.version === 3) {
      const ready = hydrateStory(compose);
      setStory(ready);
      storyRef.current = ready;
      const wanted = sectionId && ready.sections.some((item) => item.id === sectionId) ? sectionId : ready.sections[0]?.id || "";
      setActiveSectionId(wanted);
      setSentenceState(originalsOf(ready));
    }
    return true;
  }

  async function openFragment(fragment?: { journal_id?: string; revision?: number; page_id?: string; section_id?: string } | null) {
    setPage("journal");
    const pageId = String(fragment?.page_id || "");
    const sectionId = String(fragment?.section_id || "");
    if (!pageId || !currentTripId) return false;
    pendingJump.current = { page_id: pageId, section_id: sectionId };
    const loaded = (await loadExistingBook(currentTripId)) || bookRef.current;
    if (!loaded) return false;
    const ok = showFragment(loaded, pageId, sectionId);
    pendingJump.current = null;
    return ok;
  }

  async function loadPendingCards(tripId: string, epoch = sessionEpochRef.current) {
    try {
      const cards = await readJson<{ proposal?: { proposal_id: string; preview_ref: string; base_revision: number; summary: string }; suggested?: { name: string; place?: string; day?: number; start?: string; reason?: string }[]; replace_target?: { activity_id?: string; name: string; day?: number; start?: string; end?: string } | null; journal?: PatchPreview; journal_preview?: JournalPreview; journal_card?: { card_id: string; summary: string; status?: string; grant_done?: boolean; book_failed?: { code?: string; retryable?: boolean; auto_retry?: boolean; recovery?: string; message?: string } | boolean } }>(
        await api(`/api/v1/trips/${tripId}/pending-cards`),
      );
      if (sessionEpochRef.current !== epoch) return;
      setSuggestions(Array.isArray(cards.suggested) ? cards.suggested : []);
      setReplaceTarget(cards.replace_target && typeof cards.replace_target === "object" ? cards.replace_target : undefined);
      const journalPending = Boolean(cards.journal_card?.card_id && cards.journal_card.status !== "accepted" && cards.journal_card.status !== "rejected");
      if (cards.proposal) {
        setPendingProposal({
          id: cards.proposal.proposal_id,
          preview_ref: cards.proposal.preview_ref,
          base_revision: cards.proposal.base_revision,
          summary: cards.proposal.summary,
        });
        setShowDiff(true);
        if (journalPending) closePlan();
        else openPlan();
      } else {
        setPendingProposal(undefined);
        setShowDiff(false);
      }
      if (cards.journal?.before && cards.journal.after) setPatchPreview(cards.journal);
      else setPatchPreview(undefined);
      if (Array.isArray(cards.journal_preview?.moments) && cards.journal_preview.moments.length) setJournalPreview(cards.journal_preview);
      else setJournalPreview(undefined);
      if (journalPending) {
        setPendingJournal({
          id: cards.journal_card!.card_id,
          summary: cards.journal_card!.summary,
          grant_done: cards.journal_card!.grant_done,
          book_failed: cards.journal_card!.book_failed,
          status: cards.journal_card!.status,
        });
      } else {
        setPendingJournal(undefined);
      }
    } catch {
      if (sessionEpochRef.current !== epoch) return;
    }
  }

  async function confirmTripDraft() {
    if (!tripDraft?.draft_id) return;
    const saved = await readJson<{ trip_id: string }>(
      await api(`/api/v1/trips/drafts/${tripDraft.draft_id}/confirm`, {
        method: "POST",
        body: JSON.stringify({ thread_id: threadRef.current || null }),
      }),
    );
    newTripModeRef.current = false;
    setNewTripMode(false);
    setTripDraft(undefined);
    setSuggestions([]);
    await refreshTrips(saved.trip_id);
  }

  function startNewTrip() {
    if (!connected) {
      createTrip();
      setPage("companion");
      return;
    }
    newTripModeRef.current = true;
    setNewTripMode(true);
    threadRef.current = "";
    setMessages([]);
    setHistoryHasMore(false);
    setHistoryOldestSeq(undefined);
    setTripDraft(undefined);
    setPendingProposal(undefined);
    setJournalPreview(undefined);
    setShowDiff(false);
    setSuggestions([]);
    setDraft("");
    setSendFailed(false);
    setPendingText("");
    setHistoryOpen(false);
    setPage("companion");
    send("我想新建一趟行程");
  }

  async function cancelNewTrip() {
    const unfinishedThread = threadRef.current;
    newTripModeRef.current = false;
    setNewTripMode(false);
    setTripDraft(undefined);
    setSuggestions([]);
    setPendingText("");
    setSendFailed(false);
    threadRef.current = "";
    if (connected && unfinishedThread) {
      try {
        await api("/api/v1/turns", {
          method: "POST",
          body: JSON.stringify({ text: "取消", persona, trip_id: null, thread_id: unfinishedThread }),
        });
      } catch {
        /* 网络失败也先把界面恢复到已有旅行，不让用户卡在新建流程里 */
      }
    }
    if (connected && currentTripId) {
      await loadChatHistory(currentTripId);
    } else {
      setMessages([]);
    }
  }

  function dismissSuggestions() {
    setSuggestions([]);
  }

  async function deleteTrip(id?: string) {
    const target = id || currentTripId;
    if (!connected || !target) return;
    await readJson(await api(`/api/v1/trips/${target}`, { method: "DELETE" }));
    if (currentTripId === target) {
      setPlanDrawer(false);
      setPendingProposal(undefined);
      setShowDiff(false);
    }
    await refreshTrips();
  }

  function toggleSuggestion(name: string) {
    setSelectedSuggestions((list) =>
      list.includes(name) ? list.filter((item) => item !== name) : [...list, name],
    );
  }

  function toggleAllSuggestions() {
    const allNames = suggestions.map((item) => item.name).filter(Boolean);
    const selectedVisible = new Set(selectedSuggestions);
    const allSelected = allNames.length > 0 && allNames.every((name) => selectedVisible.has(name));
    setSelectedSuggestions(allSelected ? [] : allNames);
  }

  function applySuggestions() {
    if (!suggestions.length) return;
    const selected = new Set(selectedSuggestions);
    const names = suggestions
      .map((item) => item.name)
      .filter((name) => Boolean(name) && selected.has(name));
    if (!names.length) return;
    const replace = replaceTarget;
    const draftMode = newTripModeRef.current || !currentTripId;
    const text = replace
      ? `把${replace.name}换成${names.join("和")}`
      : draftMode
        ? `加入所选推荐：${names.join("、")}`
        : "加上" + names.join("和");
    if (replace) {
      send(text, {
        action: "replace_suggestions",
        params: {
          names,
          target_activity_id: replace.activity_id || "",
          target_name: replace.name,
          day: replace.day,
        },
      });
      return;
    }
    // 勾选确认即用户明确决定：草案直接写入草案，正式行程直接确认加入，不再二次确认。
    send(text, { action: "confirm_suggestions", params: { names } });
  }

  function refreshSuggestions() {
    if (!suggestions.length) return;
    if (connected && !newTripModeRef.current && currentTripId) {
      send("换一批", { action: "refresh_suggestions" });
      return;
    }
    send(newTripModeRef.current || !currentTripId ? "换一些景点推荐" : "换一些路线推荐");
  }

  async function openThread(threadId: string, tripId?: string) {
    if (!connected || !threadId) return;
    const epoch = sessionEpochRef.current;
    try {
      const body = await fetchTripHistory(tripId || null, threadId, undefined, 100);
      if (sessionEpochRef.current !== epoch) return;
      if (tripId && tripId !== currentTripId) {
        setCurrentTripId(tripId);
        setViewingId(tripId);
        setSurfaceState("ready");
        void loadPlan(tripId);
        void loadExistingBook(tripId);
        void loadPendingCards(tripId);
      }
      newTripModeRef.current = false;
      setNewTripMode(false);
      threadRef.current = body.thread_id || threadId;
      setChatThreads(body.threads || []);
      setHistoryHasMore(body.has_more);
      setHistoryOldestSeq(body.oldest_seq);
      setSuggestions([]);
      setMessages(body.messages || []);
      setHistoryOpen(false);
      setPage("companion");
    } catch {
      /* 线程读取失败时保持当前对话 */
    }
  }

  async function saveManualTrip(body: { city: string; dates: string[]; party_size: number; budget_fen: number; activities: { name: string; place?: string; day: number; start: string }[] }) {
    const draft = await readJson<NonNullable<Store["tripDraft"]>>(await api("/api/v1/trips/drafts", { method: "POST", body: JSON.stringify(body) }));
    setTripDraft(draft);
  }

  async function becomeConnected() {
    const epoch = sessionEpochRef.current + 1;
    sessionEpochRef.current = epoch;
    clearAccountSurface();
    setSurfaceState("loading");
    setConnected(true);
    setDemoMode(false);
    setApiError("");
    setSentenceState("");
    setSentenceEdited(false);
    setPolished(undefined);
    setShowPolished(false);
    setPolishCandidates([]);
    setPolishIndex(0);
    setJournalId(undefined);
    setJournalRevision(0);
    journalIdRef.current = undefined;
    journalRevisionRef.current = 0;
    artAppliedRef.current = false;
    generatingRef.current = false;
    lastArtAssetRef.current = undefined;
    lastArtJobRef.current = undefined;
    setExportWarning("");
    setMediaIds([]);
    setPhotoOrder([]);
    const fresh = blankSection("");
    setStory(layoutStory({ ...blankStory("herb"), sections: [fresh] }));
    setActiveSectionId(fresh.id);
    clearPreview();
    setTrips([]);
    setCurrentTripId("");
    setViewingId("");
    setActivities([]);
    setPlanDates([]);
    setItineraryLegs([]);
    try {
      const doc = await fetchNotices();
      if (sessionEpochRef.current === epoch) setNotice(doc);
    } catch {
      if (sessionEpochRef.current === epoch) setNotice(null);
    }
    await loadConsents(epoch);
    await refreshTrips(undefined, epoch);
    if (sessionEpochRef.current !== epoch) return;
    setPage("companion");
  }

  async function loadConsents(epoch = sessionEpochRef.current) {
    try {
      const body = await readJson<{ items?: { scope?: string; enabled?: boolean }[] }>(await api("/api/v1/consents"));
      if (sessionEpochRef.current !== epoch) return;
      for (const item of body.items || []) {
        if (item.scope === "location") setLocationOn(Boolean(item.enabled));
        if (item.scope === "cloud_image") setVisionOn(Boolean(item.enabled));
        if (item.scope === "private_index") setMemoryOn(Boolean(item.enabled));
        if (item.scope === "proactive") setNudgeOn(Boolean(item.enabled));
      }
    } catch {
      /* 授权读取失败时保持默认关闭 */
    }
  }

  async function refreshPreview(id?: string) {
    const jid = id || journalIdRef.current || journalId;
    if (!connected || !jid) return;
    setPreviewBusy(true);
    try {
      const png = await api(`/api/v1/journals/${jid}/png`);
      if (!png.ok) return;
      const url = URL.createObjectURL(await png.blob());
      if (previewRef.current) URL.revokeObjectURL(previewRef.current);
      previewRef.current = url;
      setPreviewUrl(url);
    } finally {
      setPreviewBusy(false);
    }
  }

  function clearPreview() {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    previewRef.current = undefined;
    setPreviewUrl(undefined);
    setPreviewBusy(false);
  }

  async function persistJournal(note: string, extra: { wash?: boolean; body?: string; media_ids?: string[]; force?: boolean; background_asset?: string } = {}) {
    if (generatingRef.current && !extra.force) {
      const existingId = journalIdRef.current || journalId;
      if (existingId) return { journal_id: existingId, revision: journalRevisionRef.current || journalRevision };
    }
    const wash = extra.background_asset ? false : extra.wash ?? (bgApplied && !artAppliedRef.current);
    const page = composerBind.current?.snapshot() || storyRef.current;
    const noteText = originalsOf(page) || note;
    const bodyText = extra.body ?? (showPolished && polished ? polished : noteText);
    const ids = extra.media_ids ?? mediaIds;
    const seq = ++persistSeq.current;
    const existing = journalIdRef.current || journalId;
    const compose = serializeCompose(page, ids);
    const payload: Record<string, unknown> = { original_note: noteText, body: bodyText, template, trip_id: currentTripId || null, media_ids: ids, wash };
    if (book) payload.book = withCurrentPage(book, page, bookIndex);
    if (extra.background_asset) payload.background_asset = extra.background_asset;
    if (compose) payload.compose = compose;
    const patchBody: Record<string, unknown> = { body: bodyText, template, media_ids: ids, wash };
    if (book) patchBody.book = withCurrentPage(book, page, bookIndex);
    if (extra.background_asset) patchBody.background_asset = extra.background_asset;
    if (compose) patchBody.compose = compose;
    if (existing && book && !journalDirtyRef.current && !extra.force && !extra.background_asset && extra.media_ids === undefined) {
      return { journal_id: existing, revision: journalRevisionRef.current || journalRevision || 1 };
    }
    const saved = !existing
      ? await readJson<{ journal_id: string; revision: number; warnings?: string[] }>(
          await api("/api/v1/journals", { method: "POST", body: JSON.stringify(payload) }),
        )
      : await readJson<{ journal_id: string; revision: number; warnings?: string[] }>(
          await api(`/api/v1/journals/${existing}`, {
            method: "PATCH",
            headers: { "If-Match": `"${journalRevisionRef.current || journalRevision || 1}"` },
            body: JSON.stringify(patchBody),
          }),
        );
    journalIdRef.current = saved.journal_id;
    journalRevisionRef.current = saved.revision;
    if (patchBody.book) lastSavedJournalRef.current = JSON.stringify(patchBody.book);
    journalDirtyRef.current = false;
    setJournalId(saved.journal_id);
    setJournalRevision(saved.revision);
    if (seq === persistSeq.current && !compose) await refreshPreview(saved.journal_id);
    return saved;
  }

  function applyBook(next: StoryBook, journal?: string) {
    setBook(next);
    bookRef.current = next;
    const jump = pendingJump.current;
    const jumpIndex = jump ? next.pages.findIndex((page) => page.page_id === jump.page_id) : -1;
    const index = jumpIndex >= 0 ? jumpIndex : 0;
    setBookIndex(index);
    const current = next.pages[index]?.compose;
    if (current?.version === 3) {
      const ready = hydrateStory(current);
      setStory(ready);
      storyRef.current = ready;
      const wanted = jump?.section_id && ready.sections.some((item) => item.id === jump.section_id) ? jump.section_id : ready.sections[0]?.id || "";
      setActiveSectionId(wanted);
      setSentenceState(originalsOf(ready));
    }
    if (journal) {
      journalIdRef.current = journal;
      setJournalId(journal);
    }
  }

  function setBookPage(index: number) {
    if (!book || index < 0 || index >= book.pages.length) return;
    const current = withCurrentPage(book, storyRef.current || story, bookIndex);
    const next = current.pages[index]?.compose;
    setBook(current);
    setBookIndex(index);
    if (next?.version === 3) {
      const ready = hydrateStory(next);
      setStory(ready);
      storyRef.current = ready;
      setActiveSectionId(ready.sections[0]?.id || "");
    }
  }

  async function moveBookPage(direction: number) {
    if (!connected || !book || !journalId) return;
    journalDirtyRef.current = true;
    const current = withCurrentPage(book, storyRef.current || story, bookIndex);
    const target = bookIndex + direction;
    if (target < 0 || target >= current.pages.length) return;
    const pages = [...current.pages];
    const [moved] = pages.splice(bookIndex, 1);
    pages.splice(target, 0, moved);
    const nextBook = { ...current, pages, page_count: pages.length };
    try {
      const saved = await readJson<{ journal_id: string; revision: number; book?: StoryBook }>(
        await api(`/api/v1/journals/${journalId}`, {
          method: "PATCH",
          headers: { "If-Match": `"${journalRevisionRef.current}"` },
          body: JSON.stringify({ book: nextBook }),
        }),
      );
      journalRevisionRef.current = saved.revision;
      setJournalRevision(saved.revision);
      if (saved.book) applyBook(saved.book, saved.journal_id);
      setBookIndex(target);
    } catch {
      setExportWarning("这一页还没移过去。");
    }
  }

  async function deleteBookPage() {
    if (!connected || !book || !journalId) return;
    const current = withCurrentPage(book, storyRef.current || story, bookIndex);
    if (current.pages.length <= 1) {
      setExportWarning("手账只剩最后一页了，不能删除；可以直接修改这一页。");
      return;
    }
    const pages = current.pages.filter((_, index) => index !== bookIndex);
    const target = Math.min(bookIndex, pages.length - 1);
    const nextBook = { ...current, pages, page_count: pages.length };
    try {
      const saved = await readJson<{ journal_id: string; revision: number; book?: StoryBook }>(
        await api(`/api/v1/journals/${journalId}`, {
          method: "PATCH",
          headers: { "If-Match": `"${journalRevisionRef.current}"` },
          body: JSON.stringify({ book: nextBook }),
        }),
      );
      journalRevisionRef.current = saved.revision;
      setJournalRevision(saved.revision);
      pendingJump.current = { page_id: pages[target]?.page_id || "", section_id: "" };
      if (saved.book) applyBook(saved.book, saved.journal_id);
    } catch {
      setExportWarning("这一页还没删掉。");
    }
  }

  async function generateBook() {
    if (!connected || !currentTripId) return;
    setGenerateBusy(true);
    setExportWarning("");
    try {
      const saved = await readJson< { journal_id: string; revision: number; book: StoryBook } >(
        await api(`/api/v1/trips/${currentTripId}/journal/book`, {
          method: "POST",
          body: JSON.stringify({ text: "给这趟旅行做本手账", may_generate: true }),
        }),
      );
      journalIdRef.current = saved.journal_id;
      journalRevisionRef.current = saved.revision;
      setJournalId(saved.journal_id);
      setJournalRevision(saved.revision);
      applyBook(saved.book, saved.journal_id);
    } catch {
      setExportWarning("这一趟还没有可写成手账的原话。先在对话里记下今天的事。");
    } finally {
      setGenerateBusy(false);
    }
  }

  async function undoRecord() {
    if (!connected || !currentTripId) return;
    try {
      await api(`/api/v1/trips/${currentTripId}/journal/moments/undo`, { method: "POST" });
      setRecordedHint("");
    } catch {
      setRecordedHint("刚才那条没能撤销。");
    }
  }

  async function loadCapture() {
    const tripId = serverTripId();
    const epoch = sessionEpochRef.current;
    if (!connected || !tripId) return;
    try {
      const saved = await readJson<{ enabled: boolean }>(await api(`/api/v1/trips/${tripId}/journal/capture`));
      if (sessionEpochRef.current !== epoch) return;
      setCaptureState(saved.enabled);
    } catch {
      if (sessionEpochRef.current !== epoch) return;
      setCaptureState(true);
    }
  }

  async function setCaptureOn(enabled: boolean) {
    if (!connected || !currentTripId) return;
    try {
      const saved = await readJson<{ enabled: boolean }>(
        await api(`/api/v1/trips/${currentTripId}/journal/capture`, {
          method: "POST",
          body: JSON.stringify({ enabled }),
        }),
      );
      setCaptureState(saved.enabled);
    } catch {
      setCaptureState(!enabled);
    }
  }

  async function confirmPatch() {
    if (!connected || !patchPreview) return;
    try {
      const saved = await readJson<{ journal_id: string; revision: number; compose?: StoryPage; book?: StoryBook }>(
        await api(`/api/v1/journals/${patchPreview.journal_id}/patch-apply`, {
          method: "POST",
          headers: { "If-Match": `"${patchPreview.revision}"` },
          body: JSON.stringify({ preview: patchPreview }),
        }),
      );
      journalRevisionRef.current = saved.revision;
      setJournalRevision(saved.revision);
      if (saved.book) applyBook(saved.book, saved.journal_id);
      else if (saved.compose?.version === 3) {
        setStory(saved.compose);
        storyRef.current = saved.compose;
      }
      setPatchPreview(undefined);
    } catch {
      setExportWarning("这次改稿还没写上。");
    }
  }

  async function confirmFact() {
    if (!connected || !factPreview || !currentTripId) return;
    try {
      await readJson(
        await api(`/api/v1/trips/${currentTripId}/journal/moments/correct-apply`, {
          method: "POST",
          body: JSON.stringify({ preview: factPreview }),
        }),
      );
      setFactPreview(undefined);
      setRecordedHint(`已更正为：${factPreview.after}`);
    } catch {
      setExportWarning("这句原话还没改上。");
    }
  }

  async function confirmQuestAsk() {
    if (!connected || !questAsk) return;
    try {
      if (questAsk.action === "complete") {
        const done = await readJson<{ awards?: { id?: string; title?: string; rule_id?: string }[] }>(
          await api(`/api/v1/quests/${questAsk.quest_id}/actions`, { method: "POST", body: JSON.stringify({ action: "complete" }) }),
        );
        noteAward(done.awards || []);
        if (cafeNote.trim()) {
          await api(`/api/v1/quests/${questAsk.quest_id}/materials`, {
            method: "POST",
            body: JSON.stringify({ text: cafeNote.trim(), join_journal: false, keep_note: true, kind: "note" }),
          });
        }
      } else {
        if (!cafeNote.trim()) {
          setExportWarning("先补一句原话，再决定是否放入手账。");
          return;
        }
        if (liveQuest?.state !== "done") {
          await api(`/api/v1/quests/${questAsk.quest_id}/actions`, { method: "POST", body: JSON.stringify({ action: "complete" }) });
        }
        await api(`/api/v1/quests/${questAsk.quest_id}/materials`, {
          method: "POST",
          body: JSON.stringify({ text: cafeNote.trim(), join_journal: true, kind: "note" }),
        });
      }
      setQuestAsk(undefined);
      void loadLiveQuest();
    } catch {
      setExportWarning("这次奇遇还没写上。");
    }
  }

  async function confirmUndo() {
    if (!undoAsk) return;
    try {
      const saved = await readJson<{ journal_id: string; revision: number; book?: StoryBook }>(
        await api(`/api/v1/journals/${undoAsk.journal_id}/patch-undo`, {
          method: "POST",
          headers: { "If-Match": `"${undoAsk.revision}"` },
          body: "{}",
        }),
      );
      if (saved.book) applyBook(saved.book, saved.journal_id);
      setUndoAsk(undefined);
      setRecordedHint("已恢复上一版手账。行程没有动。");
    } catch {
      setExportWarning("这次撤销还没写上。");
    }
  }

  function serverTripId(id = currentTripId) {
    return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id) ? id : "";
  }

  async function loadLiveQuest() {
    if (!connected) return;
    const epoch = sessionEpochRef.current;
    try {
      const tripId = serverTripId();
      const query = tripId ? `?trip_id=${tripId}` : "";
      const body = await readJson<{ quest?: Store["liveQuest"] }>(await api(`/api/v1/quests/active${query}`));
      if (sessionEpochRef.current !== epoch) return;
      setLiveQuest(body.quest || undefined);
    } catch {
      if (sessionEpochRef.current !== epoch) return;
      setLiveQuest(undefined);
    }
  }

  async function loadBadges() {
    if (!connected) return;
    const epoch = sessionEpochRef.current;
    try {
      const wall = await readJson<{ catalog?: BadgeRule[]; earned?: number }>(await api("/api/v1/badges?mode=game"));
      if (sessionEpochRef.current !== epoch) return;
      setBadges(wall.catalog || []);
      setBadgeEarned(wall.earned || 0);
    } catch {
      if (sessionEpochRef.current !== epoch) return;
      setBadges([]);
    }
  }

  async function loadRecords() {
    if (!connected) return;
    const epoch = sessionEpochRef.current;
    setRecordsState("loading");
    try {
      if (recordBadgeId) {
        const sourced = await readJson<{ trips?: BadgeTripGroup[] }>(await recordsFetch(`/api/v1/records?badge_id=${encodeURIComponent(recordBadgeId)}`));
        if (sessionEpochRef.current !== epoch) return;
        const groups = sourced.trips || [];
        setBadgeTrips(groups);
        const chosen = groups.some((item) => item.trip_id === recordTripId) ? recordTripId : groups[0]?.trip_id || "";
        if (chosen && chosen !== recordTripId) setRecordTripId(chosen);
        const match = groups.find((item) => item.trip_id === chosen);
        setTripRecords(match?.items || []);
        setRecordsState(match?.items?.length ? "ready" : "empty");
        return;
      }
      const tripId = serverTripId(recordTripId || currentTripId);
      if (!tripId) {
        setTripRecords([]);
        setRecordsState("empty");
        return;
      }
      if (!recordTripId) setRecordTripId(tripId);
      const listed = await readJson<{ items?: TripStoryItem[] }>(await recordsFetch(`/api/v1/trips/${tripId}/records`));
      if (sessionEpochRef.current !== epoch) return;
      setTripRecords(listed.items || []);
      setRecordsState(listed.items?.length ? "ready" : "empty");
    } catch {
      if (sessionEpochRef.current !== epoch) return;
      setTripRecords([]);
      setRecordsState("error");
    }
  }

  async function acceptLiveQuest() {
    if (!connected || !liveQuest) return;
    try {
      await api(`/api/v1/quests/${liveQuest.quest_id}/actions`, { method: "POST", body: JSON.stringify({ action: "accept" }) });
      void loadLiveQuest();
    } catch {
      setExportWarning("这次奇遇还没接受。");
    }
  }

  async function skipLiveQuest() {
    if (!connected || !liveQuest) {
      setQuestSkipped(true);
      return;
    }
    try {
      await api(`/api/v1/quests/${liveQuest.quest_id}/actions`, { method: "POST", body: JSON.stringify({ action: "skip" }) });
      void loadLiveQuest();
    } catch {
      setExportWarning("这次奇遇还没跳过。");
    }
  }

  function pickRecordTrip(id: string) {
    setRecordTripId(id);
    if (connected && id && id !== currentTripId) openTrip(id);
  }

  function openBadgeSources(badgeId: string) {
    setRecordBadgeId(badgeId);
    setRecordTripId("");
    setPage("records");
  }

  function clearBadgeSources() {
    setRecordBadgeId("");
    setBadgeTrips([]);
    setRecordTripId(currentTripId);
  }

  async function joinRecord(questId: string, note: string) {
    if (!connected) return;
    if (!note.trim()) {
      setExportWarning("先补一句原话，再决定是否放入手账。");
      return;
    }
    try {
      await api(`/api/v1/quests/${questId}/materials`, {
        method: "POST",
        body: JSON.stringify({ text: note.trim(), join_journal: true, kind: "note" }),
      });
      void loadRecords();
      if (currentTripId) void loadExistingBook(currentTripId);
    } catch {
      setExportWarning("这条还没写进手账。");
    }
  }

  async function revokeRecord(questId: string) {
    if (!connected) return;
    try {
      await api(`/api/v1/quests/${questId}/materials/revoke`, { method: "POST" });
      void loadRecords();
      if (currentTripId) void loadExistingBook(currentTripId);
    } catch {
      setExportWarning("这条还没移出手账。");
    }
  }

  async function correctRecord(momentId: string, before: string, after: string) {
    const tripId = recordTripId || currentTripId;
    if (!connected || !tripId || !after.trim()) return;
    try {
      await api(`/api/v1/trips/${tripId}/journal/moments/correct-apply`, {
        method: "POST",
        body: JSON.stringify({ preview: { trip_id: tripId, moment_id: momentId, before, after: after.trim() } }),
      });
      void loadRecords();
    } catch {
      setExportWarning("这句原话还没改上。");
    }
  }

  async function previewForget(questId: string) {
    const preview = await readJson<{ journals?: { title: string }[]; badges?: { title: string; before: string; after: string }[] }>(
      await api(`/api/v1/quests/${questId}/forget-preview`),
    );
    return { id: questId, journals: preview.journals || [], badges: preview.badges || [] };
  }

  async function confirmForget(questId: string) {
    if (!connected) return;
    try {
      await api(`/api/v1/quests/${questId}/actions`, { method: "POST", body: JSON.stringify({ action: "forget" }) });
      void loadRecords();
      void loadBadges();
    } catch {
      setExportWarning("这条记录还没删掉。");
    }
  }

  async function undoPatch() {
    if (!connected || !journalId) return;
    try {
      const saved = await readJson<{ journal_id: string; revision: number; book?: StoryBook }>(
        await api(`/api/v1/journals/${journalId}/patch-undo`, {
          method: "POST",
          headers: { "If-Match": `"${journalRevision}"` },
        }),
      );
      journalRevisionRef.current = saved.revision;
      setJournalRevision(saved.revision);
      if (saved.book) applyBook(saved.book, saved.journal_id);
    } catch {
      setExportWarning("上次手账修改还没撤销。");
    }
  }

  async function loadMoments() {
    const tripId = serverTripId();
    const epoch = sessionEpochRef.current;
    if (!connected || !tripId) return;
    try {
      const listed = await readJson<{ items?: { id: string; quote?: string; summary?: string }[] }>(
        await api(`/api/v1/trips/${tripId}/journal/moments?view=details`),
      );
      if (sessionEpochRef.current !== epoch) return;
      setTripMoments(listed.items || []);
    } catch {
      if (sessionEpochRef.current !== epoch) return;
      setTripMoments([]);
    }
  }

  async function layArt(jid: string, asset: string, jobId?: string) {
    const note = sentence.trim() || "今天先记一笔。";
    const copy = (showPolished && polished ? polished : sentence).trim() || note;
    if (jobId) {
      try {
        const applied = await readJson<{ applied?: boolean; revision?: number }>(
          await api(`/api/v1/journals/${jid}/apply`, {
            method: "POST",
            headers: { "If-Match": `"${journalRevisionRef.current || journalRevision || 1}"` },
            body: JSON.stringify({ job_id: jobId }),
          }),
        );
        if (applied.applied) {
          artAppliedRef.current = true;
          lastArtAssetRef.current = asset;
          lastArtJobRef.current = jobId;
          if (applied.revision) {
            journalRevisionRef.current = applied.revision;
            setJournalRevision(applied.revision);
          }
          setBgApplied(true);
          setArtJobId(undefined);
          await refreshPreview(jid);
          return true;
        }
      } catch {
        /* 版本已变时改走补丁，不把失败当成没出图 */
      }
    }
    const saved = await persistJournal(note, { body: copy, background_asset: asset, wash: false, force: true });
    artAppliedRef.current = true;
    lastArtAssetRef.current = asset;
    lastArtJobRef.current = jobId;
    setBgApplied(true);
    setArtJobId(undefined);
    await refreshPreview(saved.journal_id);
    return true;
  }

  async function recoverArt(jid: string) {
    if (lastArtAssetRef.current) return layArt(jid, lastArtAssetRef.current, lastArtJobRef.current);
    const budget = await readJson<{ jobs?: string[] }>(await api(`/api/v1/journals/${jid}/budget`));
    for (const jobId of budget.jobs || []) {
      const job = await readJson<{ job_id: string; status: string; result?: { background_asset?: string } }>(
        await api(`/api/v1/jobs/${jobId}`),
      );
      const asset = job.result?.background_asset || "";
      if ((job.status === "ready" || job.status === "stale") && asset.startsWith("art-")) {
        return layArt(jid, asset, job.job_id);
      }
    }
    return false;
  }

  async function addPhotos(files: File[]) {
    const room = 8 - mediaIds.length;
    if (room <= 0) {
      setExportWarning("一页最多八张图。再开一页继续贴。");
      return;
    }
    const picked = files.slice(0, room);
    if (!picked.length) return;
    const ids = await uploadPhotoFiles(picked);
    if (!ids.length) {
      setExportWarning("这些图没有传上去。");
      return;
    }
    const next = [...mediaIds, ...ids].slice(0, 8);
    setMediaIds(next);
    journalDirtyRef.current = true;
    setStory((page) => {
      const target = page.sections.find((item) => item.id === activeSectionId) ? activeSectionId : page.sections[0]?.id;
      return target ? bindPhotos(page, target, [...(page.sections.find((item) => item.id === target)?.photoIds || []), ...ids]) : distributePhotos(page, next);
    });
    setExportWarning("");
    const note = sentence.trim() || "今天先记一笔。";
    void persistJournal(note, { media_ids: next }).catch(() => setExportWarning("照片还没写进预览。"));
  }

  async function uploadPhotoFiles(files: File[]) {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    if (currentTripId) form.append("trip_id", currentTripId);
    const uploaded = await readJson<{ items: { media_id: string; status: string }[] }>(
      await api("/api/v1/media", { method: "POST", body: form }),
    );
    return uploaded.items.filter((item) => item.status === "ok").map((item) => item.media_id);
  }

  async function replacePhotos(files: File[]) {
    const picked = files.slice(0, 8);
    if (!picked.length) return;
    const ids = await uploadPhotoFiles(picked);
    if (!ids.length) {
      setExportWarning("这些图没有传上去。");
      return;
    }
    const next = ids.slice(0, 8);
    setMediaIds(next);
    setStory((page) => (activeSectionId ? bindPhotos(page, activeSectionId, next) : distributePhotos(page, next)));
    setExportWarning("");
    const note = sentence.trim() || "今天先记一笔。";
    void persistJournal(note, { media_ids: next }).catch(() => setExportWarning("照片还没写进预览。"));
  }

  function startNextPage() {
    setJournalId(undefined);
    setJournalRevision(0);
    journalIdRef.current = undefined;
    journalRevisionRef.current = 0;
    artAppliedRef.current = false;
    generatingRef.current = false;
    lastArtAssetRef.current = undefined;
    lastArtJobRef.current = undefined;
    setMediaIds([]);
    setSentenceState("");
    setSentenceEdited(false);
    setPolished(undefined);
    setShowPolished(false);
    setPolishCandidates([]);
    setPolishIndex(0);
    setPolishBusy(false);
    setSavedJournal(false);
    setExportWarning("");
    setBg("idle");
    setBgApplied(false);
    setArtJobId(undefined);
    setComposeFields(undefined);
    const fresh = blankSection("");
    setStory(layoutStory({ ...blankStory("herb"), sections: [fresh] }));
    setActiveSectionId(fresh.id);
    setSheetKey((value) => value + 1);
    clearPreview();
  }

  async function polishOne(id: string, fromCurrent?: boolean) {
    const section = story.sections.find((item) => item.id === id);
    if (!section) return;
    const source = (fromCurrent ? section.content || section.originalText : section.originalText).trim();
    if (!source) {
      setExportWarning("先写一句再润色。");
      return;
    }
    if (!connected) {
      const next = applyPolish(story, id, polishLocal(source));
      storyRef.current = next;
      setStory(next);
      setShowPolished(true);
      setExportWarning("");
      return;
    }
    setPolishBusy(true);
    setExportWarning("正在润色这一段…");
    try {
      const saved = await persistJournal(originalsOf(story) || source);
      const queued = await readJson<{ job_id: string; status: string; reason?: string }>(
        await api(`/api/v1/journals/${saved.journal_id}/enhancements`, {
          method: "POST",
          headers: { "If-Match": `"${saved.revision}"` },
          body: JSON.stringify({ kind: "text", source_text: source, style_version: "tm-compose-3-one" }),
        }),
      );
      if (queued.status === "blocked") {
        setExportWarning("润色暂时没发出去。");
        return;
      }
      const ran = await readJson<{ status: string; result?: { compose_fields?: { title?: string; subtitle?: string; content?: string; caption?: string; keywords?: string[] }; body?: string } }>(
        await api(`/api/v1/journals/${saved.journal_id}/enhancements/${queued.job_id}/run`, { method: "POST" }),
      );
      const fields = ran.result?.compose_fields;
      if (ran.status === "blocked" || !fields) {
        const next = applyPolish(story, id, polishLocal(source));
        storyRef.current = next;
        setStory(next);
        setExportWarning("模型没写完，先用本地润色。");
        return;
      }
      const next = applyPolish(story, id, fields);
      storyRef.current = next;
      setStory(next);
      setShowPolished(true);
      setExportWarning("");
      await persistJournal(originalsOf(next) || source, { body: fields.content || source });
    } catch {
      const next = applyPolish(story, id, polishLocal(source));
      storyRef.current = next;
      setStory(next);
      setExportWarning("润色没成功，还是原句。");
    } finally {
      setPolishBusy(false);
    }
  }

  async function splitAll() {
    const source = originalsOf(story) || sentence.trim();
    if (!source) {
      setExportWarning("先写一点再拆分。");
      return;
    }
    const pool = connected ? mediaIds : photoOrder;
    const useLocal = (message: string) => {
      const next = applySplit(story, source, pool);
      storyRef.current = next;
      setStory(next);
      setActiveSectionId(next.sections.find((item) => !item.locked)?.id || next.sections[0]?.id || "");
      setSentenceState(originalsOf(next));
      setExportWarning(message);
      return next;
    };
    if (!connected) {
      useLocal("");
      return;
    }
    setSplitBusy(true);
    setExportWarning("正在按地点和事件拆成几段…");
    try {
      const saved = await persistJournal(source);
      const queued = await readJson<{ job_id: string; status: string; reason?: string }>(
        await api(`/api/v1/journals/${saved.journal_id}/enhancements`, {
          method: "POST",
          headers: { "If-Match": `"${saved.revision}"` },
          body: JSON.stringify({ kind: "text", source_text: source, style_version: "tm-compose-3-split" }),
        }),
      );
      if (queued.status === "blocked") {
        useLocal("拆分没发出去，先按原文分段。");
        return;
      }
      const ran = await readJson<{ status: string; result?: { pageTitle?: string; sections?: { originalText?: string; title?: string; content?: string; subtitle?: string; caption?: string; keywords?: string[] }[] } }>(
        await api(`/api/v1/journals/${saved.journal_id}/enhancements/${queued.job_id}/run`, { method: "POST" }),
      );
      const pieces = ran.result?.sections;
      if (ran.status === "blocked" || !pieces?.length) {
        useLocal("");
        return;
      }
      const locked = story.sections.filter((item) => item.locked);
      const fresh = pieces.map((item) => {
        const section = blankSection(item.originalText || item.content || "");
        return {
          ...section,
          title: item.title || section.title,
          subtitle: item.subtitle || "",
          content: item.content || section.content,
          caption: item.caption || "",
          keywords: item.keywords || [],
          showPolished: true,
        };
      });
      const next = layoutStory({
        ...story,
        pageTitle: ran.result?.pageTitle || story.pageTitle,
        sections: [...locked, ...fresh].slice(0, 6),
      });
      storyRef.current = next;
      setStory(next);
      setActiveSectionId(next.sections[0]?.id || "");
      setSentenceState(originalsOf(next));
      setExportWarning("");
      await persistJournal(originalsOf(next));
    } catch {
      useLocal("拆分没成功，先按原文分段。");
    } finally {
      setSplitBusy(false);
    }
  }

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const doc = await fetchNotices();
        if (!cancelled) setNotice(doc);
        const session = await restoreSession();
        if (cancelled) return;
        if (session) await becomeConnected();
      } catch {
        if (!cancelled) setApiError("服务暂时连不上。");
      } finally {
        if (!cancelled) setBooting(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    setSelectedSuggestions(suggestions.map((item) => item.name).filter(Boolean));
    if (!suggestions.length) setReplaceTarget(undefined);
  }, [suggestions]);

  useEffect(() => {
    if (!connected || !live || polishBusy || splitBusy || bg === "loading") return;
    if (!originalsOf(story) && !mediaIds.length && !(showPolished && polished)) return;
    const timer = window.setTimeout(() => {
      const note = originalsOf(story) || sentence.trim() || "今天先记一笔。";
      void persistJournal(note).catch(() => undefined);
    }, 800);
    return () => window.clearTimeout(timer);
  }, [connected, live, sentence, polished, showPolished, template, polishBusy, splitBusy, bg, mediaIds.join("|"), story.pack, story.pageTitle, story.shuffle, story.sections.map((item) => [item.id, item.originalText, item.title, item.content, item.layout, item.locked, item.photoIds.join(","), item.x, item.y, JSON.stringify(item.crop || {})].join(":")).join("|")]);

  const value: Store = {
      page,
      setPage,
      planDrawer,
      openPlan,
      closePlan,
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
      openTripChat,
      returnToCurrent,
      createTrip,
      tripDraft,
      confirmTripDraft,
      newTripMode,
      startNewTrip,
      cancelNewTrip,
      deleteTrip,
      suggestions,
      replaceTarget,
      selectedSuggestions,
      toggleSuggestion,
      toggleAllSuggestions,
      applySuggestions,
      refreshSuggestions,
      dismissSuggestions,
      chatThreads,
      openThread,
      fetchTripHistory,
      historyHasMore,
      loadOlderHistory,
      historyOpen,
      setHistoryOpen,
      saveManualTrip,
      surfaceState,
      journalState,
      recordsState,
      reloadJournal: async () => {
        if (currentTripId) await loadExistingBook(currentTripId);
      },
      awardToast,
      dismissAward: () => setAwardToast(""),
      undoAsk,
      confirmUndo,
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
      expenseSummary,
      addExpense,
      deleteExpense,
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
        if (connected && currentTripId) {
          void (async () => {
            try {
              const active = await readJson<{ quest?: { quest_id: string } }>(await api(`/api/v1/quests/active?trip_id=${currentTripId}`));
              if (active.quest?.quest_id && cafeNote.trim()) {
                await api(`/api/v1/quests/${active.quest.quest_id}/materials`, {
                  method: "POST",
                  body: JSON.stringify({ text: cafeNote, join_journal: true, kind: "note" }),
                });
              }
            } catch {
              /* 演示路径仍把短评留在本页 */
            }
          })();
        }
        setPage("journal");
      },
      lakeTried,
      tryLake: () => setLakeTried(true),
      template,
      setTemplate,
      photoOrder: connected ? mediaIds.map((id) => `/api/v1/media/${id}/preview`) : live ? photoOrder : viewing.photos,
      mediaIds,
      addPhotos,
      replacePhotos,
      startNextPage,
      cyclePhoto: () => {
        if (connected) return;
        setPhotoOrder((list) => [photos.food, list[1], list[2]]);
      },
      movePhoto: (index, direction) => {
        if (connected) {
          setMediaIds((list) => {
            const next = list.slice();
            const target = index + direction;
            if (target < 0 || target >= next.length) return list;
            [next[index], next[target]] = [next[target], next[index]];
            return next;
          });
          return;
        }
        setPhotoOrder((list) => {
          const next = list.slice();
          const target = index + direction;
          if (target < 0 || target >= next.length) return list;
          [next[index], next[target]] = [next[target], next[index]];
          return next;
        });
      },
      sentence: live ? (showPolished && polished ? polished : sentence) : viewing.journalText,
      setSentence: (value) => {
        if (showPolished) {
          setPolished(value);
          setPolishCandidates((list) => {
            if (!list.length) return list;
            const next = [...list];
            const index = Math.min(polishIndex, next.length - 1);
            next[index] = value;
            return next;
          });
          return;
        }
        setSentenceState(value);
        setSentenceEdited(true);
        setShowPolished(false);
      },
      sentenceEdited,
      polished,
      showPolished,
      polishCandidates,
      polishIndex,
      polishBusy,
      polish: async (fromCurrent) => {
        const id = activeSectionId || story.sections[0]?.id;
        if (id) await polishOne(id, fromCurrent);
      },
      selectPolish: (index) => {
        if (index < 0 || index >= polishCandidates.length) return;
        const chosen = polishCandidates[index];
        setPolishIndex(index);
        setPolished(chosen);
        setShowPolished(true);
        if (connected) {
          void persistJournal(sentence.trim() || chosen, { body: chosen }).catch(() => undefined);
        }
      },
      useOriginal: () => {
        setShowPolished(false);
        setStory((page) => ({
          ...page,
          sections: page.sections.map((item) => (item.id === activeSectionId ? { ...item, showPolished: false } : item)),
        }));
      },
      usePolished: () => {
        setShowPolished(true);
        setStory((page) => ({
          ...page,
          sections: page.sections.map((item) => (item.id === activeSectionId ? { ...item, showPolished: true } : item)),
        }));
      },
      composeFields,
      sheetKey,
      bindComposer: (api) => {
        composerBind.current = api;
      },
      flushCompose: () => {
        if (!connected || !live) return;
        journalDirtyRef.current = true;
        const note = sentence.trim() || "今天先记一笔。";
        void persistJournal(note).catch(() => undefined);
      },
      noteJournal: (message) => setExportWarning(message),
      story,
      activeSectionId,
      setActiveSectionId,
      patchStory: (page) => {
        journalDirtyRef.current = true;
        setStory(page);
      },
      addSection: () => {
        journalDirtyRef.current = true;
        const section = blankSection("");
        setStory((page) => layoutStory({ ...page, sections: [...page.sections, section] }));
        setActiveSectionId(section.id);
      },
      removeSection: (id) => {
        journalDirtyRef.current = true;
        setStory((page) => {
          const sections = page.sections.filter((item) => item.id !== id);
          return layoutStory({ ...page, sections: sections.length ? sections : [blankSection("")] }, { keepLocked: true });
        });
      },
      updateSection: (id, patch) => {
        journalDirtyRef.current = true;
        setStory((page) => ({
          ...page,
          sections: page.sections.map((item) => (item.id === id ? { ...item, ...patch } : item)),
        }));
        if (patch.originalText !== undefined) {
          setSentenceState(originalsOf({ ...story, sections: story.sections.map((item) => (item.id === id ? { ...item, originalText: patch.originalText || "" } : item)) }));
          setSentenceEdited(true);
        }
      },
      mergeSection: (id) => {
        journalDirtyRef.current = true;
        setStory((page) => {
          const index = page.sections.findIndex((item) => item.id === id);
          if (index < 0 || index >= page.sections.length - 1) return page;
          const a = page.sections[index];
          const b = page.sections[index + 1];
          if (a.locked || b.locked) return page;
          const merged = {
            ...a,
            originalText: [a.originalText, b.originalText].filter(Boolean).join("\n"),
            content: [a.content, b.content].filter(Boolean).join("\n"),
            photoIds: [...a.photoIds, ...b.photoIds],
          };
          const sections = [...page.sections.slice(0, index), merged, ...page.sections.slice(index + 2)];
          return layoutStory({ ...page, sections }, { keepLocked: true });
        });
      },
      lockSection: (id) => {
        journalDirtyRef.current = true;
        setStory((page) => ({
          ...page,
          sections: page.sections.map((item) => (item.id === id ? { ...item, locked: !item.locked } : item)),
        }));
      },
      cycleSectionLayout: (id) => {
        journalDirtyRef.current = true;
        setStory((page) => cycleLayout(page, id));
      },
      bindSectionPhotos: (id, photoIds) => {
        journalDirtyRef.current = true;
        setStory((page) => bindPhotos(page, id, photoIds));
      },
      regroupUnlocked: () => {
        journalDirtyRef.current = true;
        setStory((page) => regroupUnlocked(page));
      },
      splitStory: () => void splitAll(),
      polishSection: (id) => void polishOne(id, false),
      loadSample: (name) => {
        const pool = connected ? mediaIds : photoOrder;
        const found = sampleStories(pool.length ? pool : photoOrder).find((item) => item.name === name);
        if (!found) return;
        setStory(found.page);
        setActiveSectionId(found.page.sections[0]?.id || "");
        setSentenceState(originalsOf(found.page));
      },
      splitBusy,
      bg,
      bgApplied,
      visualFamily,
      setVisualFamily,
      generateBg: async (fail) => {
        if (connected && fail) {
          setArtJobId(undefined);
          setBg("failed");
          return;
        }
        if (!connected) {
          setArtJobId(undefined);
          setBg("loading");
          window.setTimeout(() => setBg(fail ? "failed" : "ready"), 900);
          return;
        }
        if (bg === "loading" || generatingRef.current) return;
        const copy = (showPolished && polished ? polished : sentence).trim() || sentence.trim() || "今天先记一笔。";
        generatingRef.current = true;
        setBg("loading");
        setArtJobId(undefined);
        setExportWarning("");
        try {
          const saved = await persistJournal(sentence.trim() || copy, { body: copy, force: true });
          const queued = await readJson<{ job_id: string; status: string; reason?: string }>(
            await api(`/api/v1/journals/${saved.journal_id}/enhancements`, {
              method: "POST",
              headers: { "If-Match": `"${saved.revision}"` },
              body: JSON.stringify({ kind: "art", source_text: copy, visual_family: visualFamily }),
            }),
          );
          if (queued.status === "blocked") {
            if (!artAppliedRef.current && await recoverArt(saved.journal_id)) {
              setExportWarning("");
              setBg("ready");
              return;
            }
            setExportWarning(
              queued.reason === "BUDGET" || queued.reason === "ART_LIMIT"
                ? "这一页生图次数已经用完。再开一页才能按新润色换背景。"
                : queued.reason === "PRICE_UNKNOWN"
                  ? "生图还没核价，没有出图。"
                  : "这一页背景没有生成成功。",
            );
            setBg("failed");
            return;
          }
          const ran = await readJson<{ status: string; result?: { background_asset?: string }; reason?: string }>(
            await api(`/api/v1/journals/${saved.journal_id}/enhancements/${queued.job_id}/run`, { method: "POST" }),
          );
          const asset = ran.result?.background_asset || "";
          const usable = (ran.status === "ready" || ran.status === "stale") && asset && asset !== "fixture-background" && asset !== "paper-template";
          if (usable && await layArt(saved.journal_id, asset, queued.job_id)) {
            setExportWarning("");
            setBg("ready");
            return;
          }
          setExportWarning("生图没有写进这一页。当前仍是纸张底。");
          setBg("failed");
        } catch {
          try {
            const jid = journalIdRef.current || journalId;
            if (jid && !artAppliedRef.current && await recoverArt(jid)) {
              setExportWarning("");
              setBg("ready");
              return;
            }
          } catch {
            /* 没有可恢复的背景 */
          }
          setExportWarning("背景还没写进这一页。");
          setBg("failed");
        } finally {
          generatingRef.current = false;
        }
      },
      applyBg: async () => {
        if (bg !== "ready" && bg !== "failed") return;
        if (!connected) {
          setBgApplied(true);
          return;
        }
        const jid = journalIdRef.current || journalId;
        if (!jid) return;
        try {
          if (await recoverArt(jid)) {
            setExportWarning("");
            setBg("ready");
            return;
          }
          setExportWarning("还没有可铺上的背景。");
        } catch {
          setExportWarning("背景还没写进这一页。");
        }
      },
      keepJournal: () => {
        setBg("idle");
        setArtJobId(undefined);
      },
      savedJournal,
      previewUrl,
      previewBusy,
      saveJournal: () => {
        if (connected) {
          journalDirtyRef.current = true;
          const note = sentence.trim() || "今天先记一笔。";
          void persistJournal(note).then(() => setSavedJournal(true)).catch(() => setExportWarning("这一页还没保存上。"));
          return;
        }
        setSavedJournal(true);
      },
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
        const apply = () => {
          if (key === "locationOn") setLocationOn(value);
          if (key === "visionOn") setVisionOn(value);
          if (key === "memoryOn") setMemoryOn(value);
          if (key === "nudgeOn") setNudgeOn(value);
        };
        apply();
        if (!connected) return;
        const send = async () => {
          try {
            if (key === "nudgeOn") {
              await readJson(await api("/api/v1/consents", { method: "PATCH", body: JSON.stringify({ proactive: value }) }));
              return;
            }
            const scope = key === "locationOn" ? "location" : key === "visionOn" ? "cloud_image" : "private_index";
            await readJson(await api("/api/v1/media/consents", { method: "PATCH", body: JSON.stringify({ [scope]: value }) }));
          } catch {
            if (key === "locationOn") setLocationOn(!value);
            if (key === "visionOn") setVisionOn(!value);
            if (key === "memoryOn") setMemoryOn(!value);
            if (key === "nudgeOn") setNudgeOn(!value);
          }
        };
        void send();
      },
      companionNote,
      connected,
      booting,
      demoMode,
      notice,
      apiError,
      journalId,
      journalRevision,
      exportWarning,
      dismissWarning: () => setExportWarning(""),
      book,
      bookIndex,
      generateBusy,
      generateBook,
      deleteBookPage,
      setBookPage,
      openFragment,
      moveBookPage,
      patchPreview,
      journalPreview,
      confirmPatch,
      dismissPatch: () => setPatchPreview(undefined),
      recordedHint,
      undoRecord,
      captureOn,
      setCaptureOn,
      loadCapture,
      factPreview,
      confirmFact,
      dismissFact: () => setFactPreview(undefined),
      questAsk,
      setQuestAsk,
      confirmQuestAsk,
      dismissQuestAsk: () => setQuestAsk(undefined),
      liveQuest,
      loadLiveQuest,
      acceptLiveQuest,
      skipLiveQuest,
      badges,
      badgeEarned,
      loadBadges,
      tripRecords,
      loadRecords,
      recordTripId,
      recordBadgeId,
      badgeTrips,
      pickRecordTrip,
      openBadgeSources,
      clearBadgeSources,
      joinRecord,
      revokeRecord,
      correctRecord,
      previewForget,
      confirmForget,
      undoPatch,
      tripMoments,
      loadMoments,
      planRevision,
      planDates,
      itineraryLegs,
      pendingProposal,
      pendingJournal,
      signIn: async (username: string, password: string) => {
        await apiLogin(username, password);
        await becomeConnected();
      },
      signOut: async () => {
        sessionEpochRef.current += 1;
        await apiLogout();
        clearAccountSurface();
        setConnected(false);
        setDemoMode(false);
        setTrips([]);
        setCurrentTripId("");
        setViewingId("");
        setActivities([]);
        setPlanDates([]);
        setItineraryLegs([]);
        setJournalPreview(undefined);
        setJournalId(undefined);
        setPendingProposal(undefined);
        setPage("companion");
      },
      enterDemo: () => {
        sessionEpochRef.current += 1;
        restoreDemoSurface();
        setDemoMode(true);
        setConnected(false);
        setBooting(false);
        setPage("companion");
      },
      seedSample: async () => {
        if (!connected || !currentTripId) return;
        const response = await api(`/api/v1/trips/${currentTripId}/plan`, {
          method: "POST",
          body: JSON.stringify({ sample: "qinghe" }),
        });
        if (response.status !== 409) await readJson(response);
        await refreshTrips(currentTripId);
      },
      proposeCancel: async (activityId: string) => {
        if (!connected || !currentTripId) return;
        const proposal = await readJson<{
          proposal_id: string;
          preview_ref: string;
          base_revision: number;
          facts?: { before_fen?: number; after_fen?: number | null };
        }>(
          await api(`/api/v1/trips/${currentTripId}/proposals`, {
            method: "POST",
            body: JSON.stringify({ base_revision: planRevision, goal: { remove_activity_ids: [activityId], keep_locks: true } }),
          }),
        );
        const before = proposal.facts?.before_fen || 0;
        const after = proposal.facts?.after_fen || 0;
        const target = activities.find((item) => item.id === activityId);
        const label = target?.title || activityId;
        const summary = `取消「${label}」。费用由 ¥${(before / 100).toFixed(0)} 变为 ¥${(after / 100).toFixed(0)}。返程锁定不动。`;
        setPendingProposal({
          id: proposal.proposal_id,
          preview_ref: proposal.preview_ref,
          base_revision: proposal.base_revision,
          summary,
        });
        setShowDiff(true);
        setPage("plan");
      },
      confirmProposal: acceptPendingProposal,
      keepProposal: async () => {
        if (pendingProposal) {
          try {
            await api(`/api/v1/proposals/${pendingProposal.id}/decisions`, {
              method: "POST",
              headers: { "If-Match": `"${pendingProposal.base_revision}"` },
              body: JSON.stringify({
                decision: "reject",
                base_revision: pendingProposal.base_revision,
                preview_ref: pendingProposal.preview_ref,
              }),
            });
          } catch (error) {
            setExportWarning(decisionWarning(error));
            if (currentTripId) await loadPendingCards(currentTripId);
            return;
          }
        }
        setExportWarning("");
        setPendingProposal(undefined);
        setShowDiff(false);
        if (currentTripId) await loadPendingCards(currentTripId);
      },
      confirmJournalCard: async () => {
        if (!pendingJournal || !currentTripId) return;
        let saved: { journal_id?: string; text?: string };
        try {
          saved = await readJson<{ journal_id?: string; text?: string }>(
            await api(`/api/v1/trips/${currentTripId}/loop-journal/${pendingJournal.id}/decisions`, {
              method: "POST",
              body: JSON.stringify({ decision: "accept" }),
            }),
          );
        } catch (error) {
          setExportWarning(decisionWarning(error));
          await loadPendingCards(currentTripId);
          return;
        }
        setExportWarning("");
        setPendingJournal(undefined);
        if (saved.journal_id) {
          setJournalId(saved.journal_id);
          await loadExistingBook(currentTripId);
        }
        await loadPendingCards(currentTripId);
        await loadRecords();
      },
      rejectJournalCard: async () => {
        if (!pendingJournal || !currentTripId) return;
        try {
          await readJson(
            await api(`/api/v1/trips/${currentTripId}/loop-journal/${pendingJournal.id}/decisions`, {
              method: "POST",
              body: JSON.stringify({ decision: "reject" }),
            }),
          );
        } catch (error) {
          setExportWarning(decisionWarning(error));
          await loadPendingCards(currentTripId);
          return;
        }
        setExportWarning("");
        setPendingJournal(undefined);
        await loadPendingCards(currentTripId);
      },
      exportJournal: async (scale = 2) => {
        const note = sentence.trim() || "今天先记一笔。";
        try {
          if (connected) await persistJournal(note);
          if (composerBind.current) {
            await composerBind.current.exportPng(scale);
            setSavedJournal(true);
            setExportWarning("");
            return;
          }
          if (!connected) {
            setSavedJournal(true);
            return;
          }
          const jid = journalIdRef.current || journalId;
          if (!jid) throw new Error("EXPORT");
          const png = await api(`/api/v1/journals/${jid}/png`);
          if (!png.ok) throw new Error("EXPORT");
          const blob = await png.blob();
          const link = document.createElement("a");
          link.href = URL.createObjectURL(blob);
          link.download = `tripmate-journal-${jid}.png`;
          link.click();
          URL.revokeObjectURL(link.href);
          setSavedJournal(true);
          setExportWarning("");
        } catch {
          setExportWarning("这一页没有导出成功。");
        }
      },
  };

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useTrip() {
  const value = useContext(Ctx);
  if (!value) throw new Error("缺少旅行状态");
  return value;
}

function withCurrentPage(book: StoryBook, page: StoryPage, index: number): StoryBook {
  return {
    ...book,
    pages: book.pages.map((item, at) => (at === index ? { ...item, compose: page } : item)),
  };
}

function serializeCompose(page: StoryPage | ComposePage | undefined, mediaIds: string[]) {
  if (!page) return undefined;
  if (page.version === 3) {
    return {
      ...page,
      sections: page.sections.map((section) => ({
        ...section,
        photoIds: section.photoIds.filter((id) => id && !id.startsWith("data:") && !id.startsWith("blob:")),
        originalText: section.originalText.slice(0, 800),
        content: section.content.slice(0, 160),
      })),
    };
  }
  if (page.version !== 2) return undefined;
  const photos = (mediaIds.length ? mediaIds : page.photos.map((item) => item.id))
    .slice(0, 8)
    .filter((id) => id && !id.startsWith("data:") && !id.startsWith("blob:"))
    .map((id, index) => ({ id, crop: page.photos[index]?.crop }));
  return { ...page, photos };
}

