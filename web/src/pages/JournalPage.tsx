import { useState } from "react";
import { Banner, DemoTag, Shell } from "../components/Chrome";
import { JournalCanvas } from "../components/Cards";
import { useTrip } from "../state/store";

export function JournalPage() {
  const trip = useTrip();
  const [compare, setCompare] = useState(false);
  const hasBase = trip.photoOrder.length > 0 && trip.sentence.trim().length > 0;
  async function exportPng() {
    const canvas = document.createElement("canvas");
    canvas.width = 1080;
    canvas.height = 1440;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.fillStyle = "#fffdf8";
    ctx.fillRect(0, 0, 1080, 1440);
    ctx.fillStyle = "#293d35";
    ctx.font = "64px 'Ma Shan Zheng', cursive";
    ctx.fillText("湖边这一页", 72, 140);
    ctx.font = "32px 'Noto Sans SC', sans-serif";
    ctx.fillText("4月18日 · 西湖 · 已确认", 72, 200);
    let x = 72;
    for (const src of trip.photoOrder) {
      const image = await loadImage(src);
      ctx.drawImage(image, x, 260, 290, 290);
      x += 320;
    }
    ctx.font = "36px 'Noto Sans SC', sans-serif";
    wrap(ctx, trip.sentence, 72, 640, 930, 52);
    ctx.font = "40px 'Ma Shan Zheng', cursive";
    ctx.fillText("搭子留言", 72, 980);
    ctx.font = "32px 'Noto Sans SC', sans-serif";
    wrap(ctx, trip.companionNote, 72, 1040, 930, 48);
    const link = document.createElement("a");
    link.href = canvas.toDataURL("image/png");
    link.download = "tripmate-journal.png";
    link.click();
  }
  return (
    <Shell summary>
      <header>
        <h1 className="font-hand text-4xl">{trip.live ? "今日手账" : "当时的手账"}</h1>
        <p className="text-sm text-sage-deep">{trip.live ? "先改这一页，背景可以后做。" : "只供回看，不会改到正在进行的旅行。"}</p>
      </header>
      {trip.live && <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className={`rounded-full px-4 ${trip.template === "paper" ? "bg-sage text-white" : "bg-white"}`} onClick={() => trip.setTemplate("paper")}>米白手写纸</button>
        <button type="button" className={`rounded-full px-4 ${trip.template === "postcard" ? "bg-sage text-white" : "bg-white"}`} onClick={() => trip.setTemplate("postcard")}>复古明信片</button>
      </div>}
      {trip.live ? (
        <>
          <label className="mt-4 block text-sm" htmlFor="sentence">你的原句</label>
          <textarea id="sentence" value={trip.showPolished && trip.polished ? trip.polished : trip.sentence} onChange={(event) => trip.setSentence(event.target.value)} rows={3} className="mt-1 w-full rounded-3xl border border-line bg-white p-3" />
        </>
      ) : (
        <p className="mt-4 text-sm text-sage-deep">这是当时的手账，只供回看。</p>
      )}
      {trip.live && <p className="mt-2 text-sm">{trip.journalAdded ? `已加入奇遇短评：${trip.cafeNote}` : "奇遇短评要你点“加入今日手账”后才会出现。"}</p>}
      {hasBase ? <div className="mt-4"><JournalCanvas /></div> : <p className="paper mt-4 rounded-[28px] border border-line p-6">这页还空着。</p>}
      {trip.live && <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className="rounded-full border border-line bg-white px-3" onClick={trip.cyclePhoto}>换图</button>
        <button type="button" className="rounded-full border border-line bg-white px-3" onClick={() => trip.movePhoto(0, 1)}>调整顺序</button>
        <button type="button" className="rounded-full border border-line bg-white px-3" onClick={trip.polish}>润色这段话</button>
        <button type="button" className="rounded-full border border-line bg-white px-3" onClick={trip.useOriginal}>原句</button>
        <button type="button" className="rounded-full border border-line bg-white px-3" onClick={trip.usePolished}>润色版本</button>
        <button type="button" className="rounded-full bg-apricot px-3" onClick={() => trip.generateBg(false)}>生成艺术背景</button>
        <button type="button" className="rounded-full border border-line px-3" onClick={() => trip.generateBg(true)}>演示背景失败</button>
        <button type="button" className="rounded-full bg-sage px-3 text-white" onClick={trip.saveJournal}>{trip.savedJournal ? "已保存" : "保存"}</button>
        <button type="button" className="rounded-full border border-line bg-white px-3" onClick={exportPng}>导出 PNG</button>
      </div>}
      {trip.live && trip.sentenceEdited && <p className="mt-2 text-sm">你改过的原句还在，润色只是另一版。</p>}
      {trip.live && trip.bg === "loading" && <Banner>正在铺一层浅色纸纹</Banner>}
      {trip.live && trip.bg === "failed" && <Banner>背景暂时没有生成成功，当前手账仍可编辑和导出</Banner>}
      {compare && trip.bg === "ready" && <Banner>当前页仍是米白纸。应用后只多一层浅色纸纹，文字和照片位置不变。</Banner>}
      {trip.live && trip.bg === "ready" && (
        <div className="mt-3 flex gap-2">
          <span className="text-sm">增强版已准备好</span>
          <button type="button" className="rounded-full border border-line px-3" onClick={() => setCompare((value) => !value)}>对比</button>
          <button type="button" className="rounded-full border border-line px-3" onClick={trip.applyBg}>应用</button>
          <button type="button" className="rounded-full border border-line px-3" onClick={trip.keepJournal}>保留当前版</button>
        </div>
      )}
      <p className="mt-3"><DemoTag /></p>
    </Shell>
  );
}

function loadImage(src: string) {
  return new Promise<HTMLImageElement>((resolve) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.src = src;
  });
}

function wrap(ctx: CanvasRenderingContext2D, text: string, x: number, y: number, max: number, lineHeight: number) {
  let line = "";
  let top = y;
  for (const char of text) {
    if (ctx.measureText(line + char).width > max) {
      ctx.fillText(line, x, top);
      line = char;
      top += lineHeight;
    } else line += char;
  }
  ctx.fillText(line, x, top);
}
