import { useCallback, useEffect, useRef, useState } from "react";
import { drawStory, hitSection, moveSection, packs, type StoryPage } from "../composer";
import { useTrip } from "../state/store";

const PREVIEW_SCALE = 0.39;

export function JournalComposer({ compact = false, reader = false, onPickPhoto }: { compact?: boolean; reader?: boolean; onPickPhoto?: (sectionId: string) => void }) {
  const trip = useTrip();
  const sheet = useRef<HTMLCanvasElement>(null);
  const pageRef = useRef<StoryPage>(trip.story);
  const imagesRef = useRef<Record<string, HTMLImageElement>>({});
  const drag = useRef<{ x: number; y: number; page: StoryPage } | null>(null);
  const [images, setImages] = useState<Record<string, HTMLImageElement>>({});
  const [warning, setWarning] = useState("");
  const page = trip.story;
  pageRef.current = page;

  const photoIds = Array.from(new Set(page.sections.flatMap((item) => item.photoIds)));

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const loaded: Record<string, HTMLImageElement> = {};
      for (const id of photoIds) {
        try {
          loaded[id] = await loadImage(srcOf(id));
        } catch {
          /* 缺图时该片段按无图排 */
        }
      }
      if (!cancelled) {
        imagesRef.current = loaded;
        setImages(loaded);
        if (photoIds.length && !Object.keys(loaded).length) {
          setWarning("照片还没画上，点一下这段或再加一张。");
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [photoIds.join("|")]);

  const paint = useCallback(
    (next: StoryPage) => {
      const canvas = sheet.current;
      if (!canvas) return;
      try {
        const result = drawStory(canvas, next, imagesRef.current, { scale: PREVIEW_SCALE, selection: trip.activeSectionId });
        setWarning(result.warnings[0] || "");
      } catch (error) {
        setWarning(error instanceof Error ? error.message : "这一页还画不出来。");
      }
    },
    [trip.activeSectionId],
  );

  useEffect(() => {
    void document.fonts.ready.then(() => paint(page));
  }, [page, images, paint]);

  useEffect(() => {
    const bind = trip.bindComposer;
    bind({
      snapshot: () => pageRef.current,
      exportPng: async (scale = 2) => {
        await document.fonts.ready;
        const canvas = document.createElement("canvas");
        drawStory(canvas, pageRef.current, imagesRef.current, { scale, selection: null, print: true });
        const link = document.createElement("a");
        link.href = canvas.toDataURL("image/png");
        link.download = scale === 1 ? "tripmate-journal-1x.png" : "tripmate-journal-2x.png";
        link.click();
      },
    });
    return () => bind(null);
  }, [paint, trip.bindComposer, trip.noteJournal]);

  function pointer(event: React.PointerEvent<HTMLCanvasElement>) {
    const canvas = sheet.current;
    if (!canvas) return { x: 0, y: 0 };
    const box = canvas.getBoundingClientRect();
    return {
      x: ((event.clientX - box.left) / box.width) * 1080,
      y: ((event.clientY - box.top) / box.height) * 1440,
    };
  }

  return (
    <article className={reader ? "" : "mx-auto w-full max-w-[420px]"}>
      {!reader && !compact && <p className="mb-2 text-xs text-sage-deep">加图只贴在这一段上，不改字号和排版。要换样子再点「换这一段的排版」。锁定后，「重排未锁定」不会动它。</p>}
      {!reader && compact && <p className="mb-2 text-xs text-sage-deep">点空着的插画可以换成自己的照片。不放图也能导出。</p>}
      <canvas
        ref={sheet}
        className={reader ? "" : "w-full cursor-grab touch-none rounded-[28px] border border-line bg-[#fffdf4] shadow-[0_12px_30px_rgba(41,61,53,0.06)]"}
        onPointerDown={(event) => {
          const point = pointer(event);
          const hit = hitSection(pageRef.current, point.x, point.y);
          if (hit) trip.setActiveSectionId(hit);
          drag.current = { x: point.x, y: point.y, page: pageRef.current };
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onPointerMove={(event) => {
          if (!drag.current) return;
          const point = pointer(event);
          const moved = moveSection(drag.current.page, trip.activeSectionId, point.x - drag.current.x, point.y - drag.current.y);
          pageRef.current = moved;
          paint(moved);
        }}
        onPointerUp={(event) => {
          const start = drag.current;
          const point = pointer(event);
          const movedFar = start ? Math.hypot(point.x - start.x, point.y - start.y) > 8 : false;
          if (start && start.page !== pageRef.current) {
            trip.patchStory(pageRef.current);
            trip.flushCompose();
          } else if (!movedFar && onPickPhoto) {
            const hit = hitSection(pageRef.current, point.x, point.y);
            const section = pageRef.current.sections.find((item) => item.id === hit);
            if (section && !section.photoIds.length) onPickPhoto(section.id);
          }
          drag.current = null;
        }}
      />
      {warning && <p className="mt-2 text-xs text-sage-deep">{warning}</p>}
      {page.overflow && <p className="mt-2 text-xs text-sage-deep">内容超过六段，这一页先放下前面几段。再开一页继续。</p>}
      {!compact && <p className="mt-3 text-xs text-sage-deep">素材包</p>}
      {!compact && (
      <>
      <div className="mt-2 flex flex-wrap gap-2">
        {packs().map((item) => (
          <button
            key={item.id}
            type="button"
            className={`rounded-full px-3 text-sm ${page.pack === item.id ? "bg-sage text-white" : "bg-white"}`}
            onClick={() => trip.patchStory({ ...page, pack: item.id })}
          >
            {item.name}
          </button>
        ))}
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className="rounded-full border border-line bg-white px-3 text-sm" onClick={() => trip.cycleSectionLayout(trip.activeSectionId)}>
          换这一段的排版
        </button>
        <button type="button" className="rounded-full border border-line bg-white px-3 text-sm" onClick={() => trip.lockSection(trip.activeSectionId)}>
          {page.sections.find((item) => item.id === trip.activeSectionId)?.locked ? "解锁这一段" : "锁定这一段"}
        </button>
        <button type="button" className="rounded-full bg-sage px-3 text-sm text-white" onClick={() => trip.regroupUnlocked()}>
          重排未锁定
        </button>
      </div>
      </>
      )}
    </article>
  );
}

function srcOf(id: string) {
  if (id.startsWith("/") || id.startsWith("http") || id.startsWith("blob:")) return id;
  return `/api/v1/media/${id}/preview`;
}

function loadImage(src: string) {
  return new Promise<HTMLImageElement>((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("decode"));
    image.src = src;
  });
}
