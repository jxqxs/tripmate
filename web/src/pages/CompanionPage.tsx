import { useRef } from "react";
import { Banner, Shell } from "../components/Chrome";
import { InfoCard, ReliefCard } from "../components/Cards";
import { useTrip } from "../state/store";

const prompts = ["帮我安排今天", "附近有什么小发现", "把照片做成手账", "今天有点累"];

export function CompanionPage() {
  const trip = useTrip();
  const fileRef = useRef<HTMLInputElement>(null);
  const avatar = trip.persona === "gentle" ? "温" : "气";
  return (
    <Shell summary>
      {trip.browsingPast && <p className="mb-3 text-sm text-sage-deep">下面是当时留下的对话，不会重新提醒。</p>}
      {trip.live && (
        <div className="mt-4 flex gap-2">
          {(["gentle", "genki"] as const).map((id) => (
            <button key={id} type="button" onClick={() => trip.setPersona(id)} className={`flex items-center gap-2 rounded-full border px-3 ${trip.persona === id ? "border-sage bg-sage text-white" : "border-line bg-white"}`}>
              <span className="grid h-8 w-8 place-items-center rounded-full bg-apricot text-ink">{id === "gentle" ? "温" : "气"}</span>
              {id === "gentle" ? "温柔搭子" : "元气搭子"}
            </button>
          ))}
        </div>
      )}
      <p className="mt-3 flex items-center gap-2 text-sm"><span className="grid h-9 w-9 place-items-center rounded-full bg-sage text-white">{avatar}</span>{trip.persona === "gentle" ? "先听你说，再给一个选择。" : "句子短一点，累了就放慢。"}</p>
      <div className="mt-4 grid gap-3" aria-live="polite">
        {trip.messages.map((message) => (
          <article key={message.id} className={message.role === "user" ? "ml-auto w-fit max-w-[85%] rounded-3xl bg-sage px-4 py-3 text-white" : "w-full max-w-[640px] rounded-3xl bg-white px-4 py-3 shadow-[0_8px_24px_rgba(41,61,53,0.04)]"}>
            <p>{message.text}</p>
            {message.photo && <img src={message.photo} alt="你附上的照片" className="mt-2 h-28 rounded-2xl object-cover" />}
            <time className="mt-1 block text-xs opacity-70">{message.time}</time>
            {message.kind === "relief" && trip.relief === "open" && <div className="mt-3"><ReliefCard /></div>}
            {message.kind === "weather" && (
              <div className="mt-3"><InfoCard title="杭州 · 多云 22°" kind="天气 · 适用于 4月18日 · 查询 08:10" lines={["下午适合在湖边停留", "雷峰塔一段的步行用时暂时没查到"]} /></div>
            )}
            {message.kind === "place" && (
              <div className="mt-3"><InfoCard title="断桥" kind="地点 · 演示数据" lines={["现在就能看见水面和树影", "不需要再走去雷峰塔"]} /></div>
            )}
          </article>
        ))}
        {trip.sending && <Banner>正在看今天的安排</Banner>}
        {trip.sendFailed && (
          <Banner>
            这句没有送出，输入还留在下面。
            <button type="button" className="ml-2 underline" onClick={trip.retrySend}>重试</button>
          </Banner>
        )}
      </div>
      {trip.live && trip.messages.length < 3 && (
        <div className="mt-4 flex flex-wrap gap-2">
          {prompts.map((prompt) => (
            <button key={prompt} type="button" className="rounded-full border border-line bg-white px-3 text-sm" onClick={() => trip.send(prompt)}>{prompt}</button>
          ))}
        </div>
      )}
      <form className="mt-4 flex items-end gap-2" onSubmit={(event) => { event.preventDefault(); trip.send(); }}>
        <button type="button" className="rounded-full border border-line bg-white px-3" aria-label="附图" onClick={() => fileRef.current?.click()}>图</button>
        <input ref={fileRef} type="file" accept="image/*" className="hidden" onChange={(event) => {
          const file = event.target.files?.[0];
          if (!file) return;
          const reader = new FileReader();
          reader.onload = () => trip.setAttachment(String(reader.result));
          reader.readAsDataURL(file);
        }} />
        <label className="sr-only" htmlFor="ask">跟搭子说</label>
        <textarea id="ask" value={trip.draft} onChange={(event) => trip.setDraft(event.target.value)} rows={2} placeholder="说一句今天的感受" className="min-h-14 flex-1 rounded-3xl border border-line bg-white px-4 py-3" />
        <button type="submit" className="rounded-full bg-apricot px-4">发送</button>
      </form>
      <button type="button" className="mt-2 text-sm text-sage-deep underline" onClick={() => trip.send(`${trip.draft || "这句"}失败`)}>演示这条没发出去</button>
      {trip.attachment && <img src={trip.attachment} alt="待发送的照片" className="mt-2 h-16 rounded-2xl" />}
    </Shell>
  );
}
