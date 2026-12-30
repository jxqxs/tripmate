export type PageId = "companion" | "plan" | "quest" | "journal" | "records" | "overview" | "me";
export type TripPhase = "ongoing" | "upcoming" | "ended";
export type PersonaId = "gentle" | "genki";
export type ActivityStatus = "planned" | "confirmed" | "visited" | "cancelled" | "unknown";
export type QuestScene = "lake" | "cafe" | "mountain" | "idle";
export type QuestMode = "natural" | "light" | "game";
export type BgStatus = "idle" | "loading" | "ready" | "failed";
export type ConnectionState = "connected" | "auth_required" | "unavailable";

export interface Activity {
  id: string;
  day: number;
  time: string;
  title: string;
  place: string;
  transport: string;
  minutes: number | null;
  costYuan: number | null;
  priceSuffix?: string;
  status: ActivityStatus;
  locked?: boolean;
  /** 交通/住宿的绝对日期（YYYY-MM-DD），行程前/行程后锚点用于展示 */
  date?: string;
  kind?: string;
  endTime?: string;
  fromStation?: string;
  toStation?: string;
}

export interface ItineraryLeg {
  from_id: string;
  to_id: string;
  from_name: string;
  to_name: string;
  day: number;
  mode: string;
  mode_label: string;
  distance_m: number | null;
  duration_s: number | null;
  provider?: string;
  estimated?: boolean;
  reason?: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "companion";
  text: string;
  time: string;
  kind?: "relief" | "weather" | "place" | "walk";
  photo?: string;
  photos?: string[];
  details?: { route?: { headline?: string; why?: string; read_only?: boolean; plan_changed?: boolean } };
}

export interface Preference {
  id: string;
  label: string;
  source: string;
  temporary: boolean;
}

export interface MemoryItem {
  id: string;
  text: string;
  source: string;
}

export interface ServiceLink {
  id: string;
  name: string;
  state: ConnectionState;
}

export interface TripMoment {
  label: string;
  text: string;
}

export interface TripRecord {
  id: string;
  title: string;
  dates: string;
  city: string;
  year: number;
  phase: TripPhase;
  pinned: boolean;
  cover: string;
  summary: string;
  places: string[];
  notes: string[];
  journalTitle: string;
  journalText: string;
  companionNote: string;
  photos: string[];
  activities: Activity[];
  messages: ChatMessage[];
  timeline: TripMoment[];
  createdAt?: string;
}

export interface SearchHit {
  tripId: string;
  kind: "旅行" | "地点" | "笔记" | "手账";
  label: string;
  detail: string;
}

export interface BadgeRule {
  id: string;
  rule_id: string;
  title: string;
  rule: string;
  goal: number;
  group: string;
  group_name: string;
  icon: string;
  count: number;
  earned: boolean;
  status: "earned" | "progress" | "locked";
  progress: string;
}

export interface TripStoryItem {
  kind: "visit" | "quest" | "moment" | "journal";
  id: string;
  title: string;
  text: string;
  at?: string;
  occurred_on?: string;
  recorded_at?: string;
  created_at?: string;
  moment_id?: string;
  source_ref?: string;
  in_journal?: boolean;
  state?: string;
  selected?: boolean;
  fragment?: { journal_id: string; revision: number; page_id: string; section_id: string } | null;
}

export interface BadgeTripGroup {
  trip_id: string;
  title: string;
  status: string;
  items: TripStoryItem[];
}

export interface JournalPreview {
  journal_id?: string;
  revision?: number;
  moments: { quote?: string; summary?: string }[];
}

export interface PatchPreview {
  journal_id: string;
  revision: number;
  page_id: string;
  page_index: number;
  section_id: string;
  facts_unchanged: boolean;
  adoptable?: boolean;
  before: { page_title: string; title: string; content: string; originalText: string; layout: string; pack: string };
  after: { page_title: string; title: string; content: string; originalText: string; layout: string; pack: string };
}
