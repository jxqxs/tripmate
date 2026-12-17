import { useMemo, useState } from "react";
import { Shell } from "../components/Chrome";
import { phaseLabel } from "../data/mock";
import { useTrip } from "../state/store";
import type { TripPhase } from "../types";

export function RecordsPage() {
  const trip = useTrip();
  const [query, setQuery] = useState("");
  const [year, setYear] = useState("全部");
  const [city, setCity] = useState("全部");
  const [phase, setPhase] = useState<"全部" | TripPhase>("全部");
  const years = ["全部", ...new Set(trip.trips.map((item) => String(item.year)))];
  const cities = ["全部", ...new Set(trip.trips.map((item) => item.city))];
  const hits = trip.search(query);
  const cards = useMemo(
    () => trip.trips.filter((item) => (year === "全部" || String(item.year) === year) && (city === "全部" || item.city === city) && (phase === "全部" || item.phase === phase)),
    [trip.trips, year, city, phase],
  );

  return (
    <Shell summary tripBar={false}>
      <header>
        <div className="flex items-start justify-between gap-3">
          <h1 className="font-hand text-4xl">旅行记录</h1>
          <button type="button" className="grid h-11 w-11 place-items-center rounded-full bg-apricot lg:hidden" aria-label="我的与设置" onClick={() => trip.setPage("me")}>{trip.persona === "gentle" ? "温" : "气"}</button>
        </div>
        <p className="text-sm text-sage-deep">按封面回看全部旅行。打开一趟不会改变正在进行的杭州。</p>
      </header>
      <label className="mt-4 block text-sm" htmlFor="record-search">搜索旅行与回忆</label>
      <input id="record-search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="旅行、地点、笔记或手账" className="mt-1 w-full rounded-3xl border border-line bg-white px-4 py-3" />
      {query && (
        <div className="mt-3 grid gap-2">
          {hits.map((hit) => (
            <button key={`${hit.tripId}-${hit.kind}-${hit.label}`} type="button" className="rounded-2xl bg-white px-4 py-3 text-left" onClick={() => trip.openHit(hit)}>
              <span className="text-xs text-sage-deep">{hit.kind}</span>
              <strong className="mt-1 block">{hit.label}</strong>
              <span className="text-sm text-sage-deep">{hit.detail}</span>
            </button>
          ))}
          {!hits.length && <p className="paper rounded-3xl border border-line p-4">没有对上的记录。</p>}
        </div>
      )}
      <div className="mt-4 flex flex-wrap gap-2">
        <Filter label="年份" value={year} options={years} onChange={setYear} />
        <Filter label="城市" value={city} options={cities} onChange={setCity} />
        <Filter label="状态" value={phase} options={["全部", "ongoing", "upcoming", "ended"]} display={(value) => (value === "全部" ? "全部" : phaseLabel[value as TripPhase])} onChange={(value) => setPhase(value as "全部" | TripPhase)} />
      </div>
      <div className="mt-5 grid gap-4 sm:grid-cols-2">
        {cards.map((item) => (
          <button key={item.id} type="button" className="overflow-hidden rounded-[28px] border border-line bg-white text-left" onClick={() => trip.openTrip(item.id)}>
            <img src={item.cover} alt="" className="h-36 w-full object-cover" />
            <div className="p-4">
              <p className="text-xs text-sage-deep">{item.year} · {item.city} · {phaseLabel[item.phase]}</p>
              <h2 className="mt-1 text-xl">{item.title}</h2>
              <p className="text-sm">{item.dates}</p>
            </div>
          </button>
        ))}
        {!cards.length && <p className="paper rounded-[28px] border border-line p-6">这个筛选下还没有旅行。</p>}
      </div>
    </Shell>
  );
}

function Filter({ label, value, options, onChange, display }: { label: string; value: string; options: string[]; onChange: (value: string) => void; display?: (value: string) => string }) {
  return (
    <label className="text-sm">
      {label}
      <select value={value} className="ml-2 rounded-full border border-line bg-white px-3 py-2" onChange={(event) => onChange(event.target.value)}>
        {options.map((option) => (
          <option key={option} value={option}>{display ? display(option) : option}</option>
        ))}
      </select>
    </label>
  );
}
