import { Shell } from "../components/Chrome";
import { phaseLabel } from "../data/mock";
import { useTrip } from "../state/store";

export function OverviewPage() {
  const trip = useTrip();
  const record = trip.trips.find((item) => item.id === trip.viewingId);
  return (
    <Shell summary>
      <p className="text-sm text-sage-deep">{phaseLabel[trip.tripPhase]} · {trip.tripCity}</p>
      <h2 className="font-hand text-4xl">{record?.summary}</h2>
      <div className="mt-4 flex flex-wrap gap-2">
        <button type="button" className="rounded-full bg-sage px-4 text-white" onClick={() => trip.setPage("plan")}>这次行程</button>
        <button type="button" className="rounded-full border border-line bg-white px-4" onClick={() => document.getElementById("trip-photos")?.scrollIntoView({ behavior: "smooth" })}>照片</button>
        <button type="button" className="rounded-full border border-line bg-white px-4" onClick={() => trip.setPage("journal")}>手账</button>
        <button type="button" className="rounded-full border border-line bg-white px-4" onClick={() => trip.setPage("companion")}>对话</button>
      </div>
      <section className="mt-6">
        <h3 className="font-medium">经历</h3>
        {trip.experience.length ? (
          <ol className="mt-3 grid gap-3 border-l border-dashed border-sage/40 pl-4">
            {trip.experience.map((item) => (
              <li key={`${item.label}-${item.text}`}>
                <p className="text-sm text-sage-deep">{item.label}</p>
                <p>{item.text}</p>
              </li>
            ))}
          </ol>
        ) : (
          <p className="paper mt-3 rounded-[28px] border border-line p-5">这趟还没有经历。你可以先写一个日期，正在进行的旅行不会因此改变。</p>
        )}
      </section>
      <section id="trip-photos" className="mt-6">
        <h3 className="font-medium">照片</h3>
        {trip.photoOrder.length ? (
          <div className="mt-3 grid grid-cols-3 gap-2">
            {trip.photoOrder.map((src) => (
              <img key={src} src={src} alt="" className="h-28 w-full rounded-2xl object-cover" />
            ))}
          </div>
        ) : (
          <p className="mt-3 text-sm text-sage-deep">还没有照片。</p>
        )}
      </section>
      {trip.browsingPast && <p className="mt-6 text-sm text-sage-deep">只是回看。不会把这趟改成当前出行，也不会重新发出当时的提醒。</p>}
    </Shell>
  );
}
