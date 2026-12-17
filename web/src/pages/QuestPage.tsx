import { Shell } from "../components/Chrome";
import { QuestCard } from "../components/Cards";
import { useTrip } from "../state/store";
import type { QuestMode, QuestScene } from "../types";

const scenes: { id: QuestScene; label: string }[] = [
  { id: "lake", label: "西湖水边" },
  { id: "cafe", label: "咖啡馆" },
  { id: "mountain", label: "泰山午后" },
  { id: "idle", label: "只想发呆" },
];

const modes: { id: QuestMode; label: string }[] = [
  { id: "natural", label: "自然陪伴" },
  { id: "light", label: "轻探索" },
  { id: "game", label: "游戏探索" },
];

export function QuestPage() {
  const trip = useTrip();
  const sceneLabel = scenes.find((item) => item.id === trip.scene)?.label;
  return (
    <Shell summary>
      <header>
        <p className="text-sm text-sage-deep">当前场景可以改</p>
        <h1 className="font-hand text-4xl">{trip.live ? (trip.scene === "lake" ? "你正在湖边休息" : sceneLabel) : "这趟的奇遇已经过去"}</h1>
      </header>
      {!trip.live && <p className="paper rounded-[28px] border border-line p-6">这趟没有新的奇遇。回看不会发出提醒。</p>}
      {trip.live && (
        <>
          <div className="mt-4 flex flex-wrap gap-2">
            {scenes.map((item) => (
              <button key={item.id} type="button" className={`rounded-full px-3 text-sm ${trip.scene === item.id ? "bg-sage text-white" : "bg-white"}`} onClick={() => trip.setScene(item.id)}>{item.label}</button>
            ))}
          </div>
          <div className="mt-3 flex gap-2" role="group" aria-label="奇遇模式">
            {modes.map((item) => (
              <button key={item.id} type="button" className={`rounded-full border px-3 text-sm ${trip.questMode === item.id ? "border-apricot bg-apricot/30" : "border-line bg-white"}`} onClick={() => trip.setQuestMode(item.id)}>{item.label}</button>
            ))}
          </div>
          <div className="mt-5"><QuestCard /></div>
          {trip.questMode === "natural" && trip.scene !== "idle" && <p className="mt-4 text-sm text-sage-deep">自然陪伴只是陪你看一眼，不建立任务。</p>}
        </>
      )}
    </Shell>
  );
}
