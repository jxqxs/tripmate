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
  day: 1 | 2;
  time: string;
  title: string;
  place: string;
  transport: string;
  minutes: number | null;
  costYuan: number | null;
  priceSuffix?: string;
  status: ActivityStatus;
  locked?: boolean;
}

export interface ChatMessage {
  id: string;
  role: "user" | "companion";
  text: string;
  time: string;
  kind?: "relief" | "weather" | "place" | "walk";
  photo?: string;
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
}

export interface SearchHit {
  tripId: string;
  kind: "旅行" | "地点" | "笔记" | "手账";
  label: string;
  detail: string;
}
