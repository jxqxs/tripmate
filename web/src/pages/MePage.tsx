import { useState } from "react";
import { Shell } from "../components/Chrome";
import { services } from "../data/mock";
import { useTrip } from "../state/store";

const stateText = { connected: "已连接", auth_required: "需要授权", unavailable: "暂不可用" };

export function MePage() {
  const trip = useTrip();
  const [editing, setEditing] = useState<string>();
  const toggles = [
    ["locationOn", "定位", trip.locationOn],
    ["visionOn", "云端看图", trip.visionOn],
    ["memoryOn", "个人记忆", trip.memoryOn],
    ["nudgeOn", "主动提醒", trip.nudgeOn],
  ] as const;
  return (
    <Shell summary>
      <header>
        <h1 className="text-2xl">我的</h1>
        <p className="text-sm text-sage-deep">现在的搭子是{trip.persona === "gentle" ? "温柔搭子" : "元气搭子"}。切换不会改行程事实。</p>
      </header>
      <section className="mt-5">
        <h2 className="font-medium">偏好</h2>
        <div className="mt-3 grid gap-3">
          {trip.preferences.map((item) => (
            <article key={item.id} className="rounded-3xl bg-white p-4">
              {editing === item.id ? (
                <input value={item.label} aria-label="修改偏好" className="w-full rounded-2xl border border-line px-3 py-2" onChange={(event) => trip.updatePreference(item.id, event.target.value)} />
              ) : (
                <p>{item.label}</p>
              )}
              <p className="mt-1 text-sm text-sage-deep">{item.temporary ? "临时状态" : "长期喜好"} · 来源：{item.source}</p>
              <div className="mt-2 flex gap-2">
                <button type="button" className="rounded-full border border-line px-3" onClick={() => setEditing(editing === item.id ? undefined : item.id)}>修改</button>
                <button type="button" className="rounded-full border border-line px-3" onClick={() => trip.removePreference(item.id)}>删除</button>
              </div>
            </article>
          ))}
          {!trip.preferences.length && <p className="paper rounded-3xl border border-line p-4">还没有留下偏好。</p>}
        </div>
      </section>
      <section className="mt-6">
        <h2 className="font-medium">已保存的记忆</h2>
        <div className="mt-3 grid gap-3">
          {trip.memories.map((item) => (
            <article key={item.id} className="rounded-3xl bg-white p-4">
              <p>{item.text}</p>
              <p className="text-sm text-sage-deep">{item.source}</p>
              <button type="button" className="mt-2 rounded-full border border-line px-3" onClick={() => trip.removeMemory(item.id)}>删除</button>
            </article>
          ))}
          {!trip.memories.length && <p className="paper rounded-3xl border border-line p-4">记忆是空的。找不到时我会直接说。</p>}
        </div>
      </section>
      <section className="mt-6">
        <h2 className="font-medium">旅行记录</h2>
        <button type="button" className="mt-3 w-full rounded-3xl bg-white p-4 text-left" onClick={() => trip.setPage("records")}>
          <strong>查看全部旅行</strong>
          <p className="text-sm text-sage-deep">按年份、城市和状态回看。当前出行仍是杭州。</p>
        </button>
      </section>
      <section className="mt-6 grid gap-3">
        <h2 className="font-medium">授权</h2>
        {toggles.map(([key, label, value]) => (
          <label key={key} className="flex items-center justify-between rounded-3xl bg-white px-4 py-3">
            <span>{label}<span className="mt-1 block text-xs text-sage-deep">默认关闭，由你打开</span></span>
            <input type="checkbox" checked={value} onChange={(event) => trip.setToggle(key, event.target.checked)} />
          </label>
        ))}
      </section>
      <section className="mt-6">
        <h2 className="font-medium">服务连接</h2>
        <div className="mt-3 grid gap-2">
          {services.map((item) => (
            <article key={item.id} className="flex items-center justify-between rounded-3xl bg-white px-4 py-3">
              <span>{item.name}</span>
              <button type="button" className="rounded-full border border-line px-3 text-sm">{stateText[item.state]}</button>
            </article>
          ))}
        </div>
      </section>
    </Shell>
  );
}
