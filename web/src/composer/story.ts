export const PAGE_W = 1080;
export const PAGE_H = 1440;
export const MAX_SECTIONS = 6;

export type SectionLayout =
  | "banner"
  | "photo_left"
  | "photo_right"
  | "vertical_title"
  | "letter"
  | "polaroid"
  | "memo"
  | "film"
  | "ticket"
  | "stagger"
  | "route"
  | "quote"
  | "magazine"
  | "round"
  | "weave";

export const LAYOUTS: { id: SectionLayout; name: string }[] = [
  { id: "banner", name: "横幅主图" },
  { id: "photo_left", name: "左图右文" },
  { id: "photo_right", name: "右图左文" },
  { id: "vertical_title", name: "竖排标题" },
  { id: "letter", name: "信纸随笔" },
  { id: "polaroid", name: "拍立得批注" },
  { id: "memo", name: "撕纸便签" },
  { id: "film", name: "胶片侧记" },
  { id: "ticket", name: "票根记录" },
  { id: "stagger", name: "双图交错" },
  { id: "route", name: "路线小标题" },
  { id: "quote", name: "独立短句" },
  { id: "magazine", name: "杂志分栏" },
  { id: "round", name: "圆形照片" },
  { id: "weave", name: "照片穿插" },
];

export type JournalSection = {
  id: string;
  originalText: string;
  title: string;
  subtitle: string;
  content: string;
  caption: string;
  keywords: string[];
  photoIds: string[];
  crop?: { x: number; y: number; zoom: number };
  layout: SectionLayout;
  style?: "pencil" | "letter" | "column" | "memo";
  frame?: "collage" | "portrait" | "polaroid" | "postcard" | "magazine";
  motif?: "river" | "coffee" | "street" | "night" | "tree" | "book";
  hints?: string[];
  decorations: string[];
  importance: "primary" | "secondary" | "aside";
  locked: boolean;
  showPolished: boolean;
  x: number;
  y: number;
  w: number;
  h: number;
  a: number;
};

export type StoryPage = {
  version: 3;
  pack: string;
  pageTitle: string;
  place: string;
  date: string;
  shuffle: number;
  overflow: boolean;
  plan?: "solo" | "walk" | "mail" | "archive" | "transit" | "folio" | "negative" | "trio";
  header?: "script" | "press" | "index";
  sections: JournalSection[];
};

export const PAGE_PLANS = ["solo", "walk", "mail", "archive", "transit", "folio", "negative", "trio"] as const;
export const PLAN_CAPACITY: Record<(typeof PAGE_PLANS)[number], number> = {
  solo: 1,
  walk: 2,
  mail: 2,
  archive: 2,
  transit: 2,
  folio: 2,
  negative: 2,
  trio: 3,
};

export function usesScene(page: StoryPage) {
  return Boolean(page.plan && PLAN_CAPACITY[page.plan] === page.sections.length);
}

type Frame = { x: number; y: number; w: number; h: number; a: number };

const FRAMES: Record<number, Frame[][]> = {
  1: [
    [{ x: 72, y: 86, w: 936, h: 1248, a: -0.8 }],
    [{ x: 96, y: 120, w: 888, h: 1180, a: 1.2 }],
  ],
  2: [
    [
      { x: 46, y: 58, w: 652, h: 760, a: -2.6 },
      { x: 390, y: 690, w: 640, h: 690, a: 3.4 },
    ],
    [
      { x: 470, y: 48, w: 560, h: 790, a: 2.1 },
      { x: 42, y: 620, w: 640, h: 760, a: -2.8 },
    ],
  ],
  3: [
    [
      { x: 40, y: 48, w: 1000, h: 620, a: -1.2 },
      { x: 36, y: 690, w: 500, h: 690, a: -3.4 },
      { x: 540, y: 720, w: 500, h: 650, a: 4.1 },
    ],
    [
      { x: 48, y: 56, w: 560, h: 860, a: -2.2 },
      { x: 560, y: 70, w: 480, h: 520, a: 3.6 },
      { x: 520, y: 640, w: 520, h: 730, a: -1.5 },
    ],
  ],
  4: [
    [
      { x: 36, y: 44, w: 620, h: 560, a: -2.4 },
      { x: 620, y: 70, w: 420, h: 500, a: 4.2 },
      { x: 48, y: 640, w: 470, h: 740, a: 2.1 },
      { x: 530, y: 620, w: 510, h: 760, a: -3.3 },
    ],
    [
      { x: 40, y: 40, w: 1000, h: 430, a: -0.6 },
      { x: 40, y: 490, w: 480, h: 430, a: -3 },
      { x: 560, y: 470, w: 480, h: 470, a: 2.8 },
      { x: 80, y: 960, w: 920, h: 420, a: 1.1 },
    ],
  ],
  5: [
    [
      { x: 36, y: 40, w: 620, h: 500, a: -2 },
      { x: 640, y: 48, w: 400, h: 380, a: 3.5 },
      { x: 40, y: 560, w: 400, h: 420, a: 2.4 },
      { x: 460, y: 540, w: 580, h: 440, a: -2.8 },
      { x: 70, y: 1000, w: 940, h: 390, a: 1.2 },
    ],
  ],
  6: [
    [
      { x: 36, y: 36, w: 500, h: 430, a: -2.2 },
      { x: 560, y: 48, w: 480, h: 400, a: 3.1 },
      { x: 40, y: 490, w: 420, h: 430, a: 1.8 },
      { x: 480, y: 470, w: 560, h: 450, a: -2.6 },
      { x: 36, y: 950, w: 500, h: 440, a: -1.4 },
      { x: 560, y: 960, w: 480, h: 430, a: 2.7 },
    ],
  ],
};

export function clip(text: string, max: number) {
  return [...text].slice(0, max).join("");
}

export function newId() {
  return `sec-${Math.random().toString(36).slice(2, 10)}`;
}

export function blankSection(original = ""): JournalSection {
  const polished = polishLocal(original);
  return {
    id: newId(),
    originalText: original,
    title: polished.title,
    subtitle: "",
    content: polished.content,
    caption: polished.caption,
    keywords: polished.keywords,
    photoIds: [],
    layout: original ? "letter" : "memo",
    decorations: [],
    importance: "secondary",
    locked: false,
    showPolished: false,
    x: 80,
    y: 80,
    w: 920,
    h: 400,
    a: 0,
  };
}

export function blankStory(pack = "herb"): StoryPage {
  return {
    version: 3,
    pack,
    pageTitle: "",
    place: "",
    date: "",
    shuffle: 0,
    overflow: false,
    sections: [],
  };
}

export function originalsOf(page: StoryPage) {
  return page.sections.map((item) => (item.originalText || item.content || "").trim()).filter(Boolean).join("\n\n");
}

export function hydrateStory(page: StoryPage): StoryPage {
  const sections = (page.sections || []).map((section) => {
    const text = section.originalText || section.content || "";
    const base = blankSection(text);
    return {
      ...base,
      ...section,
      originalText: text,
      content: section.content || text,
      title: section.title || base.title,
      caption: section.caption || "",
      subtitle: section.subtitle || "",
      keywords: section.keywords || [],
      photoIds: section.photoIds || [],
      decorations: section.decorations || [],
      showPolished: Boolean(section.showPolished),
      locked: Boolean(section.locked),
    };
  });
  return layoutStory(
    {
      ...blankStory(page.pack || "herb"),
      ...page,
      pack: page.pack || "herb",
      shuffle: page.shuffle || 0,
      sections,
    },
    { keepLayout: true },
  );
}

export function displayOf(section: JournalSection) {
  if (section.showPolished) {
    return { title: section.title || "", subtitle: section.subtitle || "", content: section.content || "", caption: section.caption || "" };
  }
  return {
    title: section.title || polishLocal(section.originalText).title,
    subtitle: section.subtitle,
    content: section.originalText || section.content || "",
    caption: section.caption || "",
  };
}

function framesFor(count: number, shuffle: number): Frame[] {
  const n = Math.max(1, Math.min(MAX_SECTIONS, count));
  const variants = FRAMES[n] || FRAMES[6];
  return variants[Math.abs(shuffle) % variants.length].map((item) => ({ ...item }));
}

export function pickLayout(section: JournalSection, index: number, total: number): SectionLayout {
  const photos = section.photoIds.length;
  const short = [...(section.content || section.originalText)].length < 18;
  if (photos === 0 && short) return (["quote", "letter", "memo", "vertical_title"] as SectionLayout[])[index % 4];
  if (photos === 0) return (["letter", "memo", "magazine", "ticket"] as SectionLayout[])[index % 4];
  if (photos >= 2) return (["stagger", "film", "weave", "banner"] as SectionLayout[])[index % 4];
  if (section.importance === "primary" || total === 1) {
    return (["banner", "photo_left", "magazine", "photo_right"] as SectionLayout[])[index % 4];
  }
  return (["polaroid", "photo_right", "ticket", "round", "photo_left"] as SectionLayout[])[index % 5];
}

export function layoutStory(page: StoryPage, opts?: { keepLocked?: boolean; reshuffle?: boolean; keepLayout?: boolean }): StoryPage {
  const incoming = page.sections;
  const overflow = incoming.length > MAX_SECTIONS;
  const sections = incoming.slice(0, MAX_SECTIONS);
  const shuffle = opts?.reshuffle ? page.shuffle + 1 : page.shuffle;
  const frames = framesFor(Math.max(1, sections.length), shuffle);
  const placed = sections.map((section, index) => {
    if (opts?.keepLocked !== false && section.locked) return section;
    const frame = frames[Math.min(index, frames.length - 1)] || frames[0];
    const importance = index === 0 ? "primary" : index === sections.length - 1 && sections.length > 2 ? "aside" : "secondary";
    return {
      ...section,
      ...frame,
      importance: section.locked ? section.importance : importance,
      layout: section.locked || opts?.keepLayout ? section.layout : pickLayout({ ...section, importance }, index, sections.length),
    };
  });
  return { ...page, shuffle, overflow, sections: [...placed, ...incoming.slice(MAX_SECTIONS)] };
}

export function regroupUnlocked(page: StoryPage) {
  return layoutStory(page, { keepLocked: true, reshuffle: true });
}

export function cycleLayout(page: StoryPage, id: string) {
  const order = LAYOUTS.map((item) => item.id);
  return {
    ...page,
    sections: page.sections.map((section) => {
      if (section.id !== id) return section;
      const next = order[(order.indexOf(section.layout) + 1) % order.length];
      return { ...section, layout: next };
    }),
  };
}

export function moveSection(page: StoryPage, id: string, dx: number, dy: number): StoryPage {
  if (usesScene(page)) return page;
  return {
    ...page,
    sections: page.sections.map((section) => {
      if (section.id !== id || section.locked) return section;
      const x = Math.min(PAGE_W - 80, Math.max(-section.w + 80, Math.round(section.x + dx)));
      const y = Math.min(PAGE_H - 80, Math.max(-section.h + 80, Math.round(section.y + dy)));
      return { ...section, x, y };
    }),
  };
}

export function hitSection(page: StoryPage, x: number, y: number) {
  if (usesScene(page)) {
    const api = (globalThis as unknown as { TripComposer?: { hitScene?: (page: StoryPage, x: number, y: number) => string | null } }).TripComposer;
    return api?.hitScene?.(page, x, y) || null;
  }
  for (const section of [...page.sections].reverse()) {
    const cx = section.x + section.w / 2;
    const cy = section.y + section.h / 2;
    const rad = (section.a * Math.PI) / 180;
    const dx = x - cx;
    const dy = y - cy;
    const lx = dx * Math.cos(-rad) - dy * Math.sin(-rad) + section.w / 2;
    const ly = dx * Math.sin(-rad) + dy * Math.cos(-rad) + section.h / 2;
    if (lx >= 0 && ly >= 0 && lx <= section.w && ly <= section.h) return section.id;
  }
  return null;
}

export function polishLocal(text: string) {
  const raw = text.trim();
  if (!raw) return { title: "", content: "", caption: "", keywords: [] as string[] };
  const pretty = raw.match(/^(.{1,8}?)(很|真的很|好)([^。！？]{1,8})[。！？]?$/);
  if (pretty && [...raw].length <= 14) {
    return {
      title: clip(pretty[1], 10),
      content: `${pretty[2]}${pretty[3]}。落到纸上，还是觉得这几个字写轻了。`,
      caption: "",
      keywords: [pretty[1]],
    };
  }
  const first = raw.split(/[。！？\n]/).map((item) => item.trim()).filter(Boolean)[0] || raw;
  const title = clip(first.replace(/^(今天|后来|然后|接着)/, ""), 10);
  let content = raw;
  if ([...raw].length <= 12 && !raw.includes("。")) content = `${raw}。先轻轻记下。`;
  else if ([...raw].length < 18) content = raw.endsWith("。") ? raw : `${raw}。`;
  return {
    title: title || "这一段",
    content: clip(content, 80),
    caption: "",
    keywords: title ? [title] : [],
  };
}

function splitByShift(text: string) {
  const marked = text.split(/(?<=[。！？])(?=(?:后来|然后|接着|随后|后来又|到了|去了|路过|晚上|下午|早上|第二天|再往))/);
  const parts = marked.map((item) => item.trim()).filter(Boolean);
  if (parts.length >= 2) return parts;
  const sentences = text.split(/(?<=[。！？])/).map((item) => item.trim()).filter(Boolean);
  if (sentences.length < 4) return [text];
  const groups = sentences.length >= 6 ? 3 : 2;
  const size = Math.ceil(sentences.length / groups);
  const out: string[] = [];
  for (let i = 0; i < sentences.length; i += size) out.push(sentences.slice(i, i + size).join(""));
  return out.filter(Boolean);
}

function mergeTiny(chunks: string[]) {
  const out: string[] = [];
  for (const chunk of chunks) {
    const prev = out[out.length - 1];
    if (prev && [...chunk].length < 8 && [...prev].length < 28) out[out.length - 1] = `${prev}${chunk}`;
    else out.push(chunk);
  }
  return out;
}

export function splitLocal(text: string) {
  const raw = text.trim();
  if (!raw) return { pageTitle: "", sections: [] as { originalText: string; title: string; content: string; caption: string; keywords: string[] }[] };
  let chunks = raw.split(/\n{2,}/).map((item) => item.trim()).filter(Boolean);
  if (chunks.length === 1) chunks = splitByShift(chunks[0]);
  chunks = mergeTiny(chunks).slice(0, MAX_SECTIONS);
  const polished = chunks.map((item) => ({ originalText: item, ...polishLocal(item) }));
  return {
    pageTitle: clip(polished[0]?.title || "", 10),
    sections: polished,
  };
}

export function applySplit(page: StoryPage, text: string, photos: string[]) {
  const result = splitLocal(text);
  const locked = page.sections.filter((item) => item.locked);
  const fresh = result.sections.map((item, index) => {
    const section = blankSection(item.originalText);
    return {
      ...section,
      title: item.title,
      content: item.content,
      caption: item.caption,
      keywords: item.keywords,
      showPolished: true,
      photoIds: photos[index] ? [photos[index]] : [],
      importance: (index === 0 ? "primary" : "secondary") as JournalSection["importance"],
    };
  });
  const sections = [...locked, ...fresh.filter((item) => !locked.some((lock) => lock.originalText === item.originalText))];
  return layoutStory({
    ...page,
    pageTitle: page.pageTitle || result.pageTitle,
    sections: sections.length ? sections : fresh,
  });
}

export function applyPolish(page: StoryPage, id: string, fields: { title?: string; subtitle?: string; content?: string; caption?: string; keywords?: string[] }) {
  return {
    ...page,
    sections: page.sections.map((section) =>
      section.id === id
        ? {
            ...section,
            title: clip(fields.title ?? section.title, 10),
            subtitle: clip(fields.subtitle ?? section.subtitle, 12),
            content: clip(fields.content ?? section.content, 80),
            caption: clip(fields.caption ?? section.caption, 24),
            keywords: fields.keywords ?? section.keywords,
            showPolished: true,
          }
        : section,
    ),
  };
}

export function distributePhotos(page: StoryPage, photoIds: string[]) {
  if (!photoIds.length) return page;
  const unlocked = page.sections.filter((item) => !item.locked);
  const targets = unlocked.length ? unlocked : page.sections;
  if (!targets.length) return page;
  const assigned = new Map<string, string[]>();
  photoIds.forEach((id, index) => {
    const target = targets[index % targets.length];
    assigned.set(target.id, [...(assigned.get(target.id) || []), id]);
  });
  return {
    ...page,
    sections: page.sections.map((section) => {
      if (section.locked) return { ...section, photoIds: section.photoIds.filter((id) => photoIds.includes(id)) };
      return { ...section, photoIds: assigned.get(section.id) || [] };
    }),
  };
}

export function bindPhotos(page: StoryPage, id: string, photoIds: string[]) {
  return {
    ...page,
    sections: page.sections.map((section) => (section.id === id ? { ...section, photoIds } : section)),
  };
}

function sampleSection(
  original: string,
  title: string,
  content: string,
  photoIds: string[],
  layout: SectionLayout,
  importance: JournalSection["importance"] = "secondary",
): JournalSection {
  return {
    ...blankSection(original),
    title,
    content,
    showPolished: true,
    photoIds,
    layout,
    importance,
  };
}

export function sampleStories(photos: string[]): { name: string; page: StoryPage }[] {
  const [a, b, c, d] = [photos[0] || "", photos[1] || "", photos[2] || "", photos[3] || photos[0] || ""];
  const one = layoutStory({
    ...blankStory("tide"),
    pageTitle: "苏州河",
    sections: [sampleSection("苏州河很美。", "苏州河", "很美。落到纸上，还是觉得这两个字写轻了。", a ? [a] : [], "banner", "primary")],
  }, { keepLayout: true });
  const two = layoutStory({
    ...blankStory("herb"),
    pageTitle: "在上海，慢一点",
    sections: [
      sampleSection("今天去了苏州河，沿着河边走了很久。", "沿着苏州河", "顺着河岸慢慢走，走了很久。今天的路，好像不必急着走完。", a ? [a] : [], "banner", "primary"),
      sampleSection("后来在桥边买了杯咖啡，坐着发了一会儿呆。", "桥边的片刻", "买了一杯咖啡，在桥边坐下来。什么也没做，只是安安静静地发了一会儿呆。", b ? [b] : [], "polaroid"),
    ],
  }, { keepLayout: true });
  const three = layoutStory({
    ...blankStory("linen"),
    pageTitle: "一天三条路",
    sections: [
      sampleSection("上午在苏州河岸走走。", "苏州河岸", "上午的河岸没什么人。风从水面上过来，把步子放慢了一点。", a ? [a] : [], "photo_left", "primary"),
      sampleSection("中午转到武康路，老房子门口停着一辆生锈的自行车。", "武康路", "老房子门口停着一辆生锈的自行车。中午的影子，贴在墙上不太动。", b ? [b] : [], "memo"),
      sampleSection("傍晚去外滩，灯还没全亮，风已经先到了。", "外滩的风", "灯还没全亮，风已经先到了。", c ? [c] : [], "quote", "aside"),
    ],
  }, { keepLayout: true });
  const many = layoutStory({
    ...blankStory("post"),
    pageTitle: "上海碎片",
    sections: [
      sampleSection("苏州河很美。", "苏州河", "很美。写下这两个字，又觉得写得太轻了。", a ? [a] : [], "banner", "primary"),
      sampleSection("武康路的梧桐把人行道切成细格子。", "梧桐格子", "梧桐把人行道切成细格子。人从格子里走过去。", b ? [b] : [], "photo_right"),
      sampleSection("外滩的风比想象中硬。", "外滩", "风比想象中硬。", c ? [c] : [], "quote"),
      sampleSection("桥边那杯咖啡已经凉了。", "凉掉的咖啡", "桥边那杯咖啡已经凉了。也没再续一杯。", d ? [d] : [], "polaroid"),
      sampleSection("回程地铁上有人睡着，头一点一点。", "回程", "地铁上有人睡着，头一点一点。", [], "letter"),
      sampleSection("最后把票根夹进本子。", "票根", "把票根夹进本子。这一页就算写下了。", [], "ticket", "aside"),
    ],
  }, { keepLayout: true });
  return [
    { name: "单段", page: one },
    { name: "双段", page: two },
    { name: "三段", page: three },
    { name: "多段", page: many },
  ];
}
