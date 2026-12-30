import { DemoTag } from "./Chrome";
import { useTrip } from "../state/store";
import type { QuestScene } from "../types";

export function InfoCard({
  title,
  lines,
  kind,
}: {
  title: string;
  lines: string[];
  kind?: string;
}) {
  return (
    <article className="rounded-3xl border border-line bg-white p-4 shadow-[0_8px_24px_rgba(41,61,53,0.05)]">
      <div className="flex items-center justify-between gap-3">
        <h3 className="font-medium">{title}</h3>
        <DemoTag />
      </div>
      {kind && <p className="mt-1 text-xs text-sage-deep">{kind}</p>}
      <ul className="mt-3 grid gap-1 text-sm">
        {lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </article>
  );
}

export function ReliefCard() {
  const { setShowDiff, confirmRelief, keepPlan, openPlan } = useTrip();
  return (
    <article className="rounded-3xl border border-apricot/70 bg-white p-4">
      <div className="flex items-center justify-between">
        <h3 className="font-medium">下午减负方案</h3>
        <DemoTag />
      </div>
      <ul className="mt-3 grid gap-1 text-sm">
        <li>减少：雷峰塔登塔</li>
        <li>改为：断桥附近看树影</li>
        <li>少走约 25 分钟</li>
        <li>门票 ¥40 不再计入，住宿仍待核</li>
      </ul>
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className="rounded-full border border-line px-4" onClick={() => { setShowDiff(true); openPlan(); }}>查看差异</button>
        <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={confirmRelief}>确认调整</button>
        <button type="button" className="rounded-full border border-line px-4" onClick={keepPlan}>保持原计划</button>
      </div>
    </article>
  );
}

export { Timeline } from "./Timeline";

const questKinds: { id: QuestScene; category: string; place: string }[] = [
  { id: "lake", category: "构图观察", place: "水边" },
  { id: "cafe", category: "味道短评", place: "咖啡馆" },
  { id: "mountain", category: "颜色观察", place: "山色" },
  { id: "idle", category: "休息", place: "原地" },
];

export function QuestCard() {
  const trip = useTrip();
  if (trip.connected && trip.liveQuest) {
    const quest = trip.liveQuest;
    return (
      <article className="rounded-[28px] border border-line bg-white p-4">
        <p className="text-xs text-sage-deep">{quest.theme || quest.scene} · 约 {quest.minutes} 分钟 · ¥{(quest.extra_cost_fen / 100).toFixed(0)} · {quest.state}</p>
        <h3 className="mt-1 text-lg font-medium">{quest.prompt}</h3>
        <p className="mt-2 text-sm">按上面的说明做即可。自行确认完成。完成不等于放入手账，也不自动记到访。</p>
        <div className="mt-4 flex flex-wrap gap-2">
          <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={() => trip.setQuestAsk({ action: "complete", quest_id: quest.quest_id, prompt: quest.prompt })}>确认完成</button>
          <button type="button" className="rounded-full border border-line px-4" onClick={() => trip.setQuestAsk({ action: "join", quest_id: quest.quest_id, prompt: quest.prompt })}>写进手账</button>
        </div>
      </article>
    );
  }
  return (
    <article className="rounded-[28px] border border-line bg-white p-4">
      <div className="flex flex-wrap gap-2" role="group" aria-label="任务类别">
        {questKinds.map((item) => (
          <button
            key={item.id}
            type="button"
            className={`rounded-full border px-3 text-sm ${trip.scene === item.id ? "border-sage bg-sage text-white" : "border-line bg-mist"}`}
            onClick={() => trip.setScene(item.id)}
          >
            {item.category}
          </button>
        ))}
      </div>
      <QuestBody />
    </article>
  );
}

function QuestBody() {
  const trip = useTrip();
  if (trip.scene === "idle" || trip.questSkipped) {
    return (
      <div className="mt-4">
        <p className="text-xs text-sage-deep">休息 · 不建立任务</p>
        <h3 className="mt-1 text-lg font-medium">这一会儿没有要完成的事</h3>
        <p className="mt-2 text-sm">可以继续坐着。跳过不会扣进度，也不会写进手账。</p>
      </div>
    );
  }
  if (trip.scene === "cafe") {
    return (
      <div className="mt-4">
        <p className="text-xs text-sage-deep">味道短评 · 咖啡馆 · 约 5 分钟 · ¥0 · 写一句即可</p>
        <h3 className="mt-1 text-lg font-medium">记下这一杯最记得住的味道</h3>
        <p className="mt-2 text-sm">任务：喝一口或闻一下，用一句话写下味道、温度或杯子上的细节。不必拍照。完成任务不等于放入手账。</p>
        <label className="mt-4 block text-sm" htmlFor="taste">一句短评</label>
        <textarea id="taste" value={trip.cafeNote} onChange={(event) => trip.setCafeNote(event.target.value)} rows={3} className="mt-1 w-full rounded-2xl border border-line bg-cream p-3" />
        <div className="mt-3 flex gap-2" aria-label="可选评分">
          {[1, 2, 3, 4, 5].map((score) => (
            <button key={score} type="button" className={`h-11 w-11 rounded-full ${trip.cafeScore >= score ? "bg-apricot" : "bg-mist"}`} onClick={() => trip.setCafeScore(score)}>{score}</button>
          ))}
        </div>
        {!trip.cafeSaved ? (
          <button type="button" className="mt-4 rounded-full bg-sage px-4 text-white" onClick={trip.saveCafe}>记下这句</button>
        ) : (
          <button type="button" className="mt-4 rounded-full bg-apricot px-4" onClick={trip.addQuestToJournal}>加入今日手账</button>
        )}
      </div>
    );
  }
  if (trip.scene === "mountain") {
    return (
      <div className="mt-4">
        <p className="text-xs text-sage-deep">颜色观察 · 山色 · 约 3 分钟 · ¥0 · 看一眼即可</p>
        <h3 className="mt-1 text-lg font-medium">记下现在山色里最明显的一种颜色</h3>
        <p className="mt-2 text-sm">任务：朝向山壁停三分钟，说出一种颜色，例如赭石或灰绿。不必拍照，也不用走到更远处。</p>
      </div>
    );
  }
  return (
    <div className="mt-4">
      <p className="text-xs text-sage-deep">构图观察 · 水边 · 约 8 分钟 · ¥0 · 自行确认</p>
      <h3 className="mt-1 text-lg font-medium">把树影和水面一起留进画面</h3>
      <p className="mt-2 text-sm">任务：先确认你能看见岸线和倒影。手机放低，让树影占上半、水面留一条边。拍不拍都可以，看一会儿也算完成。</p>
      {trip.questMode === "game" && <p className="mt-3 rounded-2xl bg-mist px-3 py-2 text-sm">进度：树影 {trip.lakeTried ? "1/1" : "0/1"} · 跳过不影响成就</p>}
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={trip.tryLake}>{trip.lakeTried ? "已自己完成" : "开始做"}</button>
        <button type="button" className="rounded-full border border-line px-4" onClick={trip.skipQuest}>只聊聊</button>
      </div>
    </div>
  );
}

export function JournalCanvas() {
  const trip = useTrip();
  const demoWash = !trip.connected && (trip.bgApplied || trip.bg === "ready");
  if (trip.previewUrl) {
    return (
      <article id="journal-sheet" className="mx-auto w-full max-w-[420px]">
        <p className="mb-2 text-xs text-sage-deep">
          成品预览{trip.previewBusy ? " · 正在刷新" : " · 改字、换图、选润色后会更新，不必先导出"}
        </p>
        <div className="relative overflow-hidden rounded-[28px] border border-line shadow-[0_12px_30px_rgba(41,61,53,0.06)]">
          <img src={trip.previewUrl} alt="手账成品预览" className="block w-full" />
        </div>
      </article>
    );
  }
  return (
    <article
      id="journal-sheet"
      className={`paper relative mx-auto aspect-[3/4] w-full max-w-[420px] overflow-hidden rounded-[28px] border border-line p-4 shadow-[0_12px_30px_rgba(41,61,53,0.06)] ${trip.template === "postcard" ? "bg-[#f7f1e4]" : ""}`}
      style={demoWash ? { backgroundImage: "linear-gradient(160deg, rgba(233,170,120,0.28), rgba(107,142,121,0.18) 46%, rgba(255,253,248,0.2))" } : undefined}
    >
      <span className="tape absolute left-8 top-0 h-7 w-16 -rotate-6" />
      <span className="stamp absolute right-4 top-4 px-3 py-2 text-xs">{trip.connected ? trip.tripCity || "手账" : "杭州"}</span>
      <p className="font-hand text-4xl">{trip.template === "postcard" ? "一页明信片" : trip.connected ? "这一页" : "湖边这一页"}</p>
      <p className="text-sm text-sage-deep">{trip.connected ? `${trip.tripDates} · ${trip.tripCity || "未选择"}` : "4月18日 · 西湖 · 已确认"}</p>
      <div className={`mt-4 ${trip.photoOrder.length === 1 ? "" : "grid grid-cols-3 gap-2"}`}>
        {trip.photoOrder.map((src) => (
          <img
            key={src}
            src={src}
            alt=""
            className={`w-full rounded-2xl object-cover ${trip.photoOrder.length === 1 ? "h-64" : "h-24"}`}
          />
        ))}
        {trip.connected && !trip.photoOrder.length && <p className="col-span-3 text-sm text-sage-deep">还没有照片。点「添加照片」后会进预览。一页一张即可。</p>}
      </div>
      <p className="mt-4 whitespace-pre-wrap text-[15px] leading-7">{trip.sentence}</p>
      {trip.journalAdded && <p className="mt-2 text-sm">奇遇短评：{trip.cafeNote}</p>}
      <p className="mt-4 border-t border-dashed border-sage/40 pt-3 text-sm"><span className="font-hand text-xl">搭子留言</span> {trip.companionNote}</p>
    </article>
  );
}
