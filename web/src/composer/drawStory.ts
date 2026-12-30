import { clip, displayOf, PAGE_H, PAGE_W, usesScene, type JournalSection, type StoryPage } from "./story";

type Pen = {
  box: (x: number, y: number, w: number, h: number, c: string) => void;
  line: (x: number, y: number, ex: number, ey: number, c: string, width?: number, dash?: number[]) => void;
  dot: (x: number, y: number, r: number, c: string) => void;
  around: (x: number, y: number, a: number, draw: () => void) => void;
  text: (t: string, x: number, y: number, size: number, font: string, color: string, align?: string, weight?: number, max?: number) => void;
  typeFit: (t: string, x: number, y: number, size: number, w: number, font: string, col: string, wt?: number, align?: string) => void;
  paper: (ruled?: boolean) => void;
  texture: (strength: number) => void;
  rip: (x: number, y: number, w: number, h: number, c: string, angle?: number) => void;
  tape: (x: number, y: number, w: number, h: number, angle?: number, accent?: number) => void;
  sticker: (x: number, y: number, s?: number) => void;
  stamped: (x: number, y: number, r: number, angle: number, word?: string, label?: string, color?: string, small?: boolean) => void;
  shade: (blur?: number, dy?: number) => void;
  hand: string;
  display: string;
  kaiti: string;
  song: string;
  sans: string;
  mono: string;
};

type Pack = {
  id: string;
  paper: string;
  light: string;
  ink: string;
  deep: string;
  leaf: string;
  pale: string;
  rust: string;
  accent: string;
  kraft: string;
  stamp: string;
};

function journal() {
  return (globalThis as unknown as {
    TripJournal: {
      paint: (ctx: CanvasRenderingContext2D, pack: Pack, seed: number, scale: number) => Pen;
      getPack: (id: string) => Pack;
      cropBox: (iw: number, ih: number, slot: { w: number; h: number }, crop?: { x?: number; y?: number; zoom?: number }) => { x: number; y: number; w: number; h: number };
    };
  }).TripJournal;
}

function photo(
  ctx: CanvasRenderingContext2D,
  image: CanvasImageSource | undefined,
  x: number,
  y: number,
  w: number,
  h: number,
  crop?: { x?: number; y?: number; zoom?: number },
) {
  if (!image) return false;
  const iw = Number((image as HTMLImageElement).naturalWidth || (image as HTMLImageElement).width || 0);
  const ih = Number((image as HTMLImageElement).naturalHeight || (image as HTMLImageElement).height || 0);
  if (!iw || !ih) return false;
  const box = journal().cropBox(iw, ih, { w, h }, crop);
  ctx.drawImage(image, box.x, box.y, box.w, box.h, x, y, w, h);
  return true;
}

export function drawStory(
  canvas: HTMLCanvasElement,
  page: StoryPage,
  images: Record<string, CanvasImageSource>,
  opts?: { scale?: number; selection?: string | null; print?: boolean },
) {
  if (usesScene(page)) {
    try {
      return drawScene(canvas, page, images, opts);
    } catch (error) {
      const fallback = drawSections(canvas, page, images, opts);
      fallback.warnings.unshift(error instanceof Error ? error.message : "整页构图没画出来，先按片段排。");
      return fallback;
    }
  }
  return drawSections(canvas, page, images, opts);
}

function drawSections(
  canvas: HTMLCanvasElement,
  page: StoryPage,
  images: Record<string, CanvasImageSource>,
  opts?: { scale?: number; selection?: string | null; print?: boolean },
) {
  const J = journal();
  const pack = J.getPack(page.pack);
  if (!pack) throw new Error("未知素材包");
  const scale = opts?.scale ?? 1;
  const w = Math.round(PAGE_W * scale);
  const h = Math.round(PAGE_H * scale);
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("无法绘制");
  const pen = J.paint(ctx, pack, 357 + page.sections.length, scale);
  const warnings: string[] = [];
  ctx.save();
  ctx.setTransform(w / PAGE_W, 0, 0, h / PAGE_H, 0, 0);
  ctx.imageSmoothingQuality = "high";
  ctx.save();
  ctx.scale(1, PAGE_H / 1350);
  pen.paper(true);
  ctx.restore();
  pen.rip(-80, -40, 340, 90, pack.kraft, -4);
  pen.rip(760, 1380, 420, 160, pack.leaf, 6);
  if (page.pageTitle) {
    pen.typeFit(page.pageTitle, 70, 58, 28, 640, pen.sans, pack.deep, 500, "left");
    if (page.place || page.date) {
      pen.text(`${page.place}  ${page.date}`.trim(), 70, 86, 18, pen.mono, pack.deep, "left", 400, 500);
    }
  }
  for (const section of page.sections.slice(0, 6)) {
    ctx.save();
    try {
      ctx.translate(section.x + section.w / 2, section.y + section.h / 2);
      ctx.rotate((section.a * Math.PI) / 180);
      ctx.translate(-section.w / 2, -section.h / 2);
      drawSection(ctx, pen, pack, section, images, warnings);
      if (opts?.selection === section.id) {
        ctx.setLineDash([12, 7]);
        ctx.strokeStyle = "#225c54";
        ctx.lineWidth = 3;
        ctx.strokeRect(2, 2, section.w - 4, section.h - 4);
        ctx.setLineDash([]);
      }
      if (section.locked) {
        pen.box(section.w - 46, 8, 34, 22, pack.deep);
        pen.text("锁", section.w - 29, 25, 14, pen.sans, pack.paper, "center", 700, 30);
      }
    } finally {
      ctx.restore();
    }
  }
  ctx.save();
  ctx.scale(1, PAGE_H / 1350);
  pen.texture(0.16);
  ctx.restore();
  ctx.restore();
  if (page.overflow) warnings.push("这一页先放下六段，其余请再开一页。");
  return { warnings };
}

function drawScene(
  canvas: HTMLCanvasElement,
  page: StoryPage,
  images: Record<string, CanvasImageSource>,
  opts?: { scale?: number; selection?: string | null; print?: boolean },
) {
  const api = (globalThis as unknown as {
    TripComposer: {
      render: (
        canvas: HTMLCanvasElement,
        page: StoryPage,
        images: Record<string, CanvasImageSource>,
        options: { scale?: number; selection?: string | string[] | null; print?: boolean },
      ) => { warnings: string[]; model: { blocks: { id: string; section?: unknown }[]; photos: { section: string }[] } };
    };
  }).TripComposer;
  if (!api?.render) throw new Error("整页构图还没装上");
  const selected = opts?.selection
    ? page.sections.findIndex((item) => item.id === opts.selection)
    : -1;
  const selection =
    selected < 0
      ? null
      : page.plan === "solo" || page.plan === "trio"
        ? [`copy${selected + 1}`, ["hero", "near", "roll"][selected]]
        : [selected ? "last" : "first", ["hero", "near"][selected]];
  const result = api.render(canvas, page, images, {
    scale: opts?.scale ?? 1,
    selection,
    print: opts?.print ?? false,
  });
  return { warnings: result.warnings || [] };
}

function pics(section: JournalSection, images: Record<string, CanvasImageSource>) {
  return section.photoIds.map((id) => images[id]).filter(Boolean);
}

function drawSection(
  ctx: CanvasRenderingContext2D,
  pen: Pen,
  pack: Pack,
  section: JournalSection,
  images: Record<string, CanvasImageSource>,
  warnings: string[],
) {
  const copy = displayOf(section);
  const photos = pics(section, images);
  const { w, h, layout } = section;
  const title = clip(copy.title, 10);
  const body = (copy.content || "").trim();
  const caption = (copy.caption || "").trim();
  const seed = Array.from(section.id).reduce((sum, ch) => (sum * 31 + ch.charCodeAt(0)) >>> 0, 1);

  function heading(x: number, y: number, size: number, width: number, font = pen.kaiti) {
    if (!title) return;
    pen.typeFit(title, x, y, size, width, font, pack.ink, 700, "left");
  }
  function prose(x: number, y: number, width: number, height: number, font = pen.kaiti, start = 28, text = body, avoid?: { x: number; y: number; w: number; h: number }) {
    if (!text) return;
    ctx.font = `400 ${start}px ${font}`;
    const step = start * 1.45;
    const rows: { text: string; x: number; width: number }[] = [];
    for (const para of text.split(/\r?\n/)) {
      let row = "";
      let rowX = x;
      let rowW = width;
      const flush = () => {
        if (row.trim()) rows.push({ text: row, x: rowX, width: rowW });
        row = "";
      };
      for (const ch of Array.from(para.trim() || " ")) {
        const lineY = y + rows.length * step;
        if (avoid && lineY + start >= avoid.y && lineY <= avoid.y + avoid.h) {
          rowX = x;
          rowW = Math.max(48, Math.min(width, avoid.x - x - 12));
        } else {
          rowX = x;
          rowW = width;
        }
        if (ctx.measureText(row + ch).width <= rowW || !row) row += ch;
        else {
          flush();
          row = ch;
        }
      }
      flush();
    }
    const maxLines = Math.max(1, Math.floor(height / step));
    if (rows.length > maxLines) warnings.push("这段字有点长，可换一种局部排版，字号保持不变。");
    rows.slice(0, maxLines).forEach((row, i) => pen.text(row.text, row.x, y + i * step, start, font, pack.ink, "left", 400, row.width));
  }
  function pinPhoto(x: number, y: number, size = Math.min(168, w * 0.3)) {
    if (!photos[0]) return;
    pen.shade(10, 5);
    pen.box(x - 8, y - 8, size + 16, size * 1.18 + 28, "#fffdf8");
    ctx.shadowColor = "transparent";
    photo(ctx, photos[0], x, y, size, size * 1.18, section.crop);
    pen.tape(x + size * 0.2, y - 14, Math.min(110, size * 0.55), 16, -8);
  }
  function deco() {
    if (seed % 3 === 0) pen.tape(w * 0.18, 6, Math.min(160, w * 0.28), 22, -8);
    if (seed % 4 === 1) pen.sticker(w - 40, 36, 70);
    if (seed % 5 === 2) pen.stamped(w - 48, h - 42, 42, 8, clip(title || "旅", 2), pack.stamp, pack.rust, true);
  }

  if (layout === "banner") {
    heading(8, 48, Math.min(56, h * 0.09), w - 24);
    const top = 70;
    const ph = Math.min(h * 0.46, h - 260);
    pen.shade(12, 6);
    if (!photo(ctx, photos[0], 6, top, w - 12, ph, section.crop)) pen.rip(6, top, w - 12, ph, pack.kraft, -2);
    ctx.shadowColor = "transparent";
    prose(10, top + ph + 40, w - 24, h - top - ph - 70, pen.kaiti, 26);
    deco();
    return;
  }
  if (layout === "photo_left" || layout === "photo_right") {
    const left = layout === "photo_left";
    const pw = w * 0.52;
    const px = left ? 0 : w - pw;
    const tx = left ? pw + 18 : 8;
    pen.shade(10, 5);
    if (!photo(ctx, photos[0], px, 8, pw - 8, h - 16, section.crop)) pen.rip(px, 8, pw - 8, h - 16, pack.light, 2);
    ctx.shadowColor = "transparent";
    heading(tx, 48, 42, w - pw - 28);
    if (copy.subtitle) pen.text(copy.subtitle, tx, 78, 18, pen.sans, pack.deep, "left", 400, w - pw - 30);
    prose(tx, 110, w - pw - 30, h - 130, pen.kaiti, 24);
    return;
  }
  if (layout === "vertical_title") {
    const chars = Array.from(title || "记");
    chars.forEach((ch, i) => pen.text(ch, 18, 50 + i * Math.min(52, (h - 60) / chars.length), 40, pen.song, pack.ink, "left", 700, 48));
    pen.box(64, 12, 4, h - 24, pack.rust);
    pinPhoto(w - Math.min(176, w * 0.32) - 18, 24);
    prose(90, 36, w - 140, h - 60, pen.kaiti, 24);
    return;
  }
  if (layout === "letter") {
    pen.rip(0, 0, w, h, "#fffdf5", 0);
    heading(24, 48, 36, w - 80, pen.hand);
    pen.line(24, 58, Math.min(w - 40, 24 + title.length * 36), 58, pack.accent, 6);
    const photoSize = Math.min(168, w * 0.3);
    const photoX = w - photoSize - 20;
    prose(28, 92, w - 56, h - 120, pen.kaiti, 26, body, photos[0] ? { x: photoX - 8, y: 72, w: photoSize + 24, h: photoSize * 1.18 + 42 } : undefined);
    pinPhoto(photoX, 86, photoSize);
    pen.tape(w * 0.7, 4, 120, 20, 8, 1);
    return;
  }
  if (layout === "polaroid") {
    const border = 18;
    const foot = 70;
    pen.shade(14, 8);
    pen.box(0, 0, w, h, "#fffdf8");
    ctx.shadowColor = "transparent";
    if (!photo(ctx, photos[0], border, border, w - border * 2, h - border - foot)) {
      pen.box(border, border, w - border * 2, h - border - foot, pack.pale);
    }
    pen.text(caption || title || body, w / 2, h - 28, 22, pen.hand, pack.ink, "center", 400, w - 30);
    return;
  }
  if (layout === "memo") {
    pen.rip(0, 0, w, h, pack.light, -1);
    heading(22, 44, 32, w - 50, pen.hand);
    const memoSize = Math.min(150, w * 0.34);
    const memoX = w - memoSize - 16;
    prose(22, 78, w - 48, h - 100, pen.kaiti, 22, body, photos[0] ? { x: memoX - 8, y: 50, w: memoSize + 24, h: memoSize * 1.18 + 42 } : undefined);
    pinPhoto(memoX, 64, memoSize);
    pen.tape(w * 0.55, 2, 110, 18, 6);
    return;
  }
  if (layout === "film") {
    const strip = w * 0.58;
    pen.box(0, 0, strip, h, pack.deep);
    const slots = Math.max(1, photos.length || 1);
    const sh = (h - 20) / slots;
    for (let i = 0; i < slots; i++) {
      const im = photos[i] || photos[0];
      pen.box(10, 10 + i * sh, strip - 20, sh - 12, pack.paper);
      if (im) photo(ctx, im, 16, 16 + i * sh, strip - 32, sh - 24);
    }
    heading(strip + 16, 40, 28, w - strip - 28);
    prose(strip + 16, 70, w - strip - 32, h - 90, pen.song, 20);
    return;
  }
  if (layout === "ticket") {
    pen.box(0, 0, w, 86, pack.kraft);
    for (let i = 0; i < 9; i++) pen.dot(14 + i * ((w - 28) / 8), 86, 7, pack.paper);
    pen.text(caption || "TICKET", 18, 34, 16, pen.mono, pack.ink, "left", 700, 200);
    heading(18, 70, 28, w - 40, pen.song);
    prose(18, 120, w - 36, h - 140, pen.kaiti, 22);
    return;
  }
  if (layout === "stagger") {
    const a = photos[0];
    const b = photos[1] || photos[0];
    pen.shade(10, 5);
    if (a) photo(ctx, a, 0, 10, w * 0.62, h * 0.58);
    ctx.shadowColor = "transparent";
    if (b) photo(ctx, b, w * 0.38, h * 0.32, w * 0.6, h * 0.55);
    heading(12, h - 48, 28, w * 0.5);
    prose(w * 0.42, 24, w * 0.54, h * 0.28, pen.kaiti, 20);
    return;
  }
  if (layout === "route") {
    const stops = [title, ...body.split(/[。！？]/).map((item) => item.trim()).filter(Boolean).slice(0, 3)];
    pen.line(36, 30, 36, h - 30, pack.deep, 3, [8, 10]);
    stops.forEach((stop, i) => {
      const y = 40 + i * ((h - 70) / Math.max(1, stops.length - 1 || 1));
      pen.dot(36, y, 8, pack.rust);
      pen.text(clip(stop, 12), 60, y + 8, 22, i === 0 ? pen.kaiti : pen.sans, pack.ink, "left", i === 0 ? 700 : 400, w - 80);
    });
    if (photos[0]) photo(ctx, photos[0], w * 0.55, h * 0.2, w * 0.4, h * 0.6);
    return;
  }
  if (layout === "quote") {
    deco();
    const phrase = clip(caption || body || title, 24);
    pen.typeFit(phrase, 20, h * 0.55, Math.min(48, h * 0.18), w - 40, pen.hand, pack.ink, 400, "left");
    if (title && title !== phrase) pen.text(title, 24, 48, 20, pen.sans, pack.deep, "left", 500, w - 50);
    pinPhoto(w - Math.min(140, w * 0.28) - 16, 56, Math.min(140, w * 0.28));
    pen.sticker(w - 70, h - 80, 90);
    return;
  }
  if (layout === "magazine") {
    heading(4, 70, Math.min(78, w / Math.max(2, title.length)), w - 8, pen.song);
    pen.line(6, 86, w - 6, 86, pack.ink, 2);
    const col = (w - 36) / 2;
    const chars = Array.from(body);
    const mid = Math.ceil(chars.length / 2);
    prose(8, 110, col, h - 130, pen.song, 20, chars.slice(0, mid).join(""));
    prose(24 + col, 110, col, h - 130, pen.song, 20, chars.slice(mid).join(""));
    if (photos[0]) photo(ctx, photos[0], w * 0.62, h * 0.55, w * 0.34, h * 0.38);
    return;
  }
  if (layout === "round") {
    const r = Math.min(w, h) * 0.36;
    ctx.save();
    ctx.beginPath();
    ctx.arc(r + 16, r + 16, r, 0, Math.PI * 2);
    ctx.clip();
    if (!photo(ctx, photos[0], 16, 16, r * 2, r * 2)) {
      ctx.fillStyle = pack.pale;
      ctx.fill();
    }
    ctx.restore();
    heading(r * 2 + 28, 48, 32, w - r * 2 - 40);
    prose(r * 2 + 28, 80, w - r * 2 - 44, h - 100, pen.kaiti, 22);
    return;
  }
  if (layout === "weave") {
    const n = Math.max(1, photos.length);
    const cellW = (w - 20) / Math.min(n, 3);
    photos.slice(0, 3).forEach((im, i) => photo(ctx, im, 6 + i * cellW, 8, cellW - 10, h * 0.42));
    heading(10, h * 0.52, 30, w - 20);
    prose(10, h * 0.58, w - 20, h * 0.38, pen.kaiti, 22);
    return;
  }
  heading(8, 40, 32, w - 16);
  prose(8, 70, w - 16, h - 90);
}
