import "./catalog.js";
import "./materials.js";
import "./plans.js";
import "./illustrations.js";
import "./compose.js";
import "./scenes.js";
import "./fonts.css";

export type ComposePage = {
  version: 2;
  plan: string;
  pack: string;
  title: string;
  place: string;
  date: string;
  first: string;
  last: string;
  label1: string;
  label2: string;
  stops: [string, string, string];
  blocks: ComposeBlock[];
  photos: { id: string; crop?: { x: number; y: number; zoom: number } }[];
  split: number;
};

export type ComposeBlock = {
  id: string;
  kind: string;
  style: string;
  x: number;
  y: number;
  w: number;
  h: number;
  a: number;
  hidden?: boolean;
};

export type ComposeFields = {
  title: string;
  label1: string;
  first: string;
  label2: string;
  last: string;
};

export type { JournalSection, SectionLayout, StoryPage } from "./story";
export {
  LAYOUTS,
  PAGE_PLANS,
  PLAN_CAPACITY,
  applyPolish,
  applySplit,
  bindPhotos,
  blankSection,
  blankStory,
  cycleLayout,
  distributePhotos,
  hitSection,
  hydrateStory,
  layoutStory,
  moveSection,
  originalsOf,
  polishLocal,
  regroupUnlocked,
  sampleStories,
  splitLocal,
  usesScene,
} from "./story";
export { drawStory } from "./drawStory";

type ComposerApi = {
  plans: { id: string; name: string; summary: string; defaultPack: string; fragments: { label: string; ids: string[] }[] }[];
  packs?: unknown;
  styles: Record<string, string>;
  kinds: Record<string, [string, string[]]>;
  limits: Record<string, number>;
  width: number;
  height: number;
  blank: (plan?: string, pack?: string) => ComposePage;
  validate: (page: ComposePage) => boolean;
  changePlan: (page: ComposePage, id: string) => ComposePage;
  regroup: (page: ComposePage, id?: string) => ComposePage;
  sectionOf: (page: ComposePage, id: string) => { label: string; ids: string[] };
  shift: (page: ComposePage, id: string, dx: number, dy: number, whole?: boolean) => ComposePage;
  partition: (count: number, split?: number) => { hero: number[]; near: number[]; roll: number[] };
  draw: (canvas: HTMLCanvasElement, page: ComposePage, images: CanvasImageSource[], opts?: { scale?: number; selection?: string | string[] | null }) => { warnings: string[]; blocks: ComposeBlock[]; slots: unknown[] };
  pick: (result: unknown, x: number, y: number, photosOnly?: boolean) => { id: string; index: number } | null;
  local: (block: ComposeBlock, x: number, y: number) => { x: number; y: number };
};

type JournalApi = {
  packs: { id: string; name: string; description: string; leaf: string; pale: string; accent: string }[];
  getPack: (id: string) => unknown;
};

function root() {
  return globalThis as unknown as { TripComposer: ComposerApi; TripJournal: JournalApi };
}

export function composer() {
  const api = root().TripComposer;
  if (!api?.draw || !api.blank) throw new Error("组合手账还没装上");
  return api;
}

export function packs() {
  return root().TripJournal?.packs || [];
}

export function clip(text: string, max: number) {
  return [...text].slice(0, max).join("");
}

export function isoDate(raw: string) {
  const match = raw.match(/(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})/);
  if (!match) return "";
  const value = `${match[1]}-${match[2].padStart(2, "0")}-${match[3].padStart(2, "0")}`;
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) return "";
  return new Date(parsed).toISOString().slice(0, 10) === value ? value : "";
}
