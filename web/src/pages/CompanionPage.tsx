import { useEffect, useRef, useState } from "react";
import { Banner, Modal, Shell } from "../components/Chrome";
import { InfoCard, ReliefCard } from "../components/Cards";
import { Icon } from "../components/icons";
import { ItineraryPreview } from "../components/ItineraryPreview";
import { useTrip } from "../state/store";

const prompts = ["推荐路线", "确认", "先不改", "换一批", "把第二页写短一点", "给这趟旅行做本手账"];

function localDate(iso: string, zone: string) {
  const stamp = iso ? new Date(iso) : new Date();
  return new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(stamp);
}

function tripDayState(dates: string, nowIso: string, zone: string) {
  const found = dates.match(/\d{4}-\d{2}-\d{2}/g) || [];
  const today = localDate(nowIso, zone);
  if (!found.length) return { day: 1, label: "今天", phase: "unknown" as const };
  const start = found[0] ?? "";
  const end = found[found.length - 1] ?? start;
  if (today < start) return { day: 1, label: "出发预览", phase: "before" as const };
  if (today > end) return { day: Math.max(1, found.length), label: "回顾", phase: "after" as const };
  const day = Math.max(1, Math.round((Date.parse(`${today}T00:00:00Z`) - Date.parse(`${start}T00:00:00Z`)) / 86400000) + 1);
  return { day, label: "今天", phase: "during" as const };
}

const questState: Record<string, string> = {
  offered: "待接受",
  taken: "进行中",
  doing: "进行中",
  review: "待确认",
  done: "已完成",
  skipped: "已跳过",
};

export function CompanionPage() {
  const trip = useTrip();
  const fileRef = useRef<HTMLInputElement>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const selectAllRef = useRef<HTMLInputElement>(null);
  const scrollRef = useRef(0);
  const lastMessageIdRef = useRef("");
  const [questOpen, setQuestOpen] = useState(false);
  const zone = trip.notice?.timezone || "Asia/Shanghai";
  const dayState = tripDayState(trip.tripDates, trip.notice?.business_now || "", zone);
  const today = trip.activities
    .filter((item) => item.day === dayState.day && item.status !== "cancelled")
    .slice()
    .sort((left, right) => String(left.time).localeCompare(String(right.time)) || String(left.id).localeCompare(String(right.id)));
  const next = today.find((item) => item.status !== "visited") || today[0];
  const quest = trip.liveQuest;
  const questLabel = quest ? questState[quest.state] || quest.state : "暂无";
  const selectedSuggestionSet = new Set(trip.selectedSuggestions);
  const selectedSuggestionCount = trip.suggestions.filter((item) => selectedSuggestionSet.has(item.name)).length;
  const allSuggestionsSelected = trip.suggestions.length > 0 && selectedSuggestionCount === trip.suggestions.length;
  const replaceTarget = trip.replaceTarget;

  useEffect(() => {
    if (trip.connected) {
      void trip.loadBadges();
      void trip.loadLiveQuest();
      void trip.loadCapture();
    }
  }, [trip.connected, trip.questMode, trip.currentTripId]);

  useEffect(() => {
    const node = logRef.current;
    if (!node) return;
    const lastId = trip.messages[trip.messages.length - 1]?.id || "";
    if (lastId && lastId !== lastMessageIdRef.current) {
      lastMessageIdRef.current = lastId;
      node.scrollTop = node.scrollHeight;
    }
  }, [trip.messages, trip.sending]);

  function rememberScroll() {
    if (logRef.current) scrollRef.current = logRef.current.scrollTop;
  }

  function restoreChat() {
    requestAnimationFrame(() => {
      if (logRef.current) logRef.current.scrollTop = scrollRef.current;
      inputRef.current?.focus();
    });
  }

  function openAgenda() {
    rememberScroll();
    trip.openPlan();
  }

  function openQuest() {
    rememberScroll();
    setQuestOpen(true);
  }

  useEffect(() => {
    if (!trip.planDrawer) restoreChat();
  }, [trip.planDrawer]);

  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = selectedSuggestionCount > 0 && !allSuggestionsSelected;
    }
  }, [selectedSuggestionCount, allSuggestionsSelected]);

  return (
    <Shell fixed>
      <div className="workspace">
        <div className="mobile-strip">
          <button type="button" onClick={openAgenda}>
            <small>
              <Icon name="route" /> {dayState.label}行程
            </small>
            <b>
              {next ? `${next.time}　${next.title}` : "这一天还空着"} ›
            </b>
          </button>
          <button type="button" onClick={openQuest}>
            <small>
              <Icon name="star" /> 奇遇 · {questLabel}
            </small>
            <b>{quest?.prompt || "还没有合适的奇遇"} ›</b>
          </button>
        </div>
        <section className="chat panel">
          <div className="cap">
            <div className="flex">
              <span className="face">
                <Icon name="leaf" />
              </span>
              <div>
                <h2>
                  {trip.persona === "gentle" ? "温柔搭子" : "元气搭子"} <span className="topstatus">· 旅行伴侣</span>
                </h2>
                <p className="sub">
                  {trip.tripTitle}　/　{trip.tripDates}
                </p>
              </div>
            </div>
            <div className="flex" style={{ gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
              <button type="button" className="soft mini" onClick={() => trip.setPage("journal")}>
                <Icon name="book" /> 看手账
              </button>
            </div>
          </div>
          <div className="chat-flow" id="log" ref={logRef} aria-live="polite">
            {trip.historyHasMore && (
              <div style={{ textAlign: "center" }}>
                <button type="button" className="ghost mini" onClick={() => void trip.loadOlderHistory()}>
                  加载更早的聊天记录
                </button>
              </div>
            )}
            <div className="divider">{trip.tripDates}</div>
            {trip.newTripMode && (
              <article>
                <p className="guide">正在新建行程</p>
                <p>直接在下面说城市、日期、人数和预算就行；没想好的可以跳过或之后补充。推荐路线后可以点“全部加入草案”，确认后点“确认创建行程”。</p>
                <div className="actions">
                  <button type="button" className="ghost mini" onClick={trip.cancelNewTrip}>
                    返回上一趟
                  </button>
                </div>
              </article>
            )}
            {trip.messages.map((message) => (
              <div key={message.id}>
                <div className={`msg${message.role === "user" ? " mine" : ""}`}>
                  {message.role !== "user" && (
                    <span className="face sm">
                      <Icon name="leaf" />
                    </span>
                  )}
                  <div className="bubble">
                    {message.text}
                    {message.photo && <img src={message.photo} alt="你附上的照片" style={{ marginTop: 8, height: 96, borderRadius: 12, objectFit: "cover" }} />}
                    {message.photos?.map((src) => (
                      <img key={src} src={src} alt="记下的照片" style={{ marginTop: 8, height: 96, marginRight: 6, borderRadius: 12, objectFit: "cover" }} />
                    ))}
                    {message.details?.route?.why && (
                      <details className="route-why" data-route-why="1">
                        <summary>为什么选这里</summary>
                        <p>{message.details.route.why}</p>
                      </details>
                    )}
                  </div>
                </div>
                {message.role !== "user" && /还没有连接途牛/.test(message.text) && (
                  <div className="chat-action">
                    <button type="button" className="soft mini" onClick={() => trip.setPage("me")}>
                      去「我的 → 服务连接」授权
                    </button>
                  </div>
                )}
                {message.kind === "relief" && trip.relief === "open" && (
                  <div className="chat-action">
                    <ReliefCard />
                  </div>
                )}
                {message.kind === "weather" && (
                  <div className="chat-action">
                    <InfoCard title="杭州 · 多云 22°" kind="天气 · 适用于 4月18日 · 查询 08:10" lines={["下午适合在湖边停留", "雷峰塔一段的步行用时暂时没查到"]} />
                  </div>
                )}
                {message.kind === "place" && (
                  <div className="chat-action">
                    <InfoCard title="断桥" kind="地点 · 演示数据" lines={["现在就能看见水面和树影", "不需要再走去雷峰塔"]} />
                  </div>
                )}
              </div>
            ))}
            {trip.surfaceState === "loading" && <Banner>正在载入这趟旅行</Banner>}
            {trip.surfaceState === "error" && <Banner tone="warn">旅行没有载入。可以重试登录。</Banner>}
            {trip.connected && trip.surfaceState === "empty" && !trip.newTripMode && (
              <article>
                <p className="guide">还没有旅行。点左侧导航栏的「新建旅行」，在对话里告诉我城市、日期、人数和预算就行，想安排的地方可以说，没想好也可以先跳过；我会在对话里整理成行程草案，确认后再保存。</p>
              </article>
            )}
            {trip.tripDraft && (
              <article className="pending-card">
                <p className="guide">行程草案 · 确认前不会保存</p>
                <p>
                  {trip.tripDraft.city}　{trip.tripDraft.dates.join("、")}　{trip.tripDraft.party_size} 人　
                  {trip.tripDraft.budget_fen === 0 ? "预算不限" : `预算 ${trip.tripDraft.budget_fen / 100} 元`}
                </p>
                {trip.tripDraft.activities.map((item) => (
                  <p key={`${item.name}-${item.start}`}>
                    {item.day ? `第${item.day}天 ` : ""}{item.start}　{item.name}
                    {item.place ? `　·　${item.place}` : ""}
                  </p>
                ))}
                {!trip.tripDraft.activities.length && <p className="guide">还没有具体活动，确认后也可以在对话里慢慢补充。</p>}
                <p className="guide">可以点按钮创建，也可以直接回复“确认”；不合适可以说“取消”。</p>
                <div className="actions">
                  <button type="button" className="primary" onClick={() => void trip.confirmTripDraft()}>
                    确认创建行程
                  </button>
                  <button type="button" className="ghost" onClick={() => inputRef.current?.focus()}>
                    继续补充
                  </button>
                  <button type="button" className="ghost" onClick={() => trip.send("取消")}>
                    取消草案
                  </button>
                </div>
              </article>
            )}
            {trip.suggestions.length > 0 && (
              <article className="pending-card">
                <p className="guide">
                  {replaceTarget
                    ? `替换建议 · 把第${replaceTarget.day || 1}天的「${replaceTarget.name}」换成所选地点`
                    : `路线建议 · 还没有写入${trip.newTripMode || !trip.currentTripId ? "草案" : "行程"}`}
                </p>
                <div className="suggestion-list" role="group" aria-label="推荐景点">
                  {trip.suggestions.map((item) => {
                    const checked = selectedSuggestionSet.has(item.name);
                    return (
                      <label className={`suggestion-item${checked ? " selected" : ""}`} key={`${item.day || 1}-${item.start || ""}-${item.name}`}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => trip.toggleSuggestion(item.name)}
                          aria-label={`选择 ${item.name}`}
                        />
                        <span className="suggestion-copy">
                          {item.day ? `第${item.day}天 ` : ""}{item.start || ""} {item.name}
                          {item.reason ? <span className="guide"> · {item.reason}</span> : null}
                        </span>
                      </label>
                    );
                  })}
                </div>
                <label className="suggestion-all">
                  <input
                    ref={selectAllRef}
                    type="checkbox"
                    checked={allSuggestionsSelected}
                    onChange={trip.toggleAllSuggestions}
                    aria-label="全选推荐景点"
                  />
                  <span>全选</span>
                  <span className="suggestion-count">
                    已选 {selectedSuggestionCount}/{trip.suggestions.length}
                  </span>
                </label>
                <p className="guide">
                  {replaceTarget
                    ? "勾选想换上的地点，点“替换所选”会先生成改动预览，再确认后才会替换正式行程。"
                    : trip.newTripMode || !trip.currentTripId
                      ? "勾选想去的景点后点“加入所选到草案”，景点会直接加入草案。“确认创建行程”只负责保存草案，不会把未加入的推荐带进去。"
                      : "勾选想去的景点后点“加入所选”，系统会把所选景点和原行程一起重新排好时间。"}
                </p>
                <div className="actions">
                  <button type="button" className="primary" disabled={selectedSuggestionCount === 0} onClick={() => trip.applySuggestions()}>
                    {replaceTarget
                      ? `替换所选${selectedSuggestionCount > 0 ? `（${selectedSuggestionCount}）` : ""}`
                      : allSuggestionsSelected
                        ? trip.newTripMode || !trip.currentTripId
                          ? "全部加入草案"
                          : "全部加入行程"
                        : trip.newTripMode || !trip.currentTripId
                          ? `加入所选到草案${selectedSuggestionCount > 0 ? `（${selectedSuggestionCount}）` : ""}`
                          : `加入所选${selectedSuggestionCount > 0 ? `（${selectedSuggestionCount}）` : ""}`}
                  </button>
                  <button type="button" className="ghost" onClick={() => trip.refreshSuggestions()}>
                    换一批
                  </button>
                  <button type="button" className="ghost" onClick={trip.dismissSuggestions}>
                    {replaceTarget ? "先不换了" : "先不加了"}
                  </button>
                </div>
              </article>
            )}
            {trip.undoAsk && (
              <article>
                <p className="guide">撤销手账修改</p>
                <p>确认后恢复上一版文字，行程不会回退。</p>
                <div className="actions">
                  <button type="button" className="primary" onClick={() => void trip.confirmUndo()}>
                    确认撤销
                  </button>
                </div>
              </article>
            )}
            {trip.awardToast && (
              <Banner>
                成就：{trip.awardToast}
                <button type="button" className="link" onClick={trip.dismissAward}>
                  知道了
                </button>
              </Banner>
            )}
            {trip.exportWarning && (
              <Banner tone="warn">
                {trip.exportWarning}
                <button type="button" className="link" onClick={trip.dismissWarning}>
                  知道了
                </button>
              </Banner>
            )}
            {trip.sending && <Banner>正在看今天的安排</Banner>}
            {trip.sendFailed && (
              <Banner>
                这句没有送出，输入还留在下面。
                <button type="button" className="link" onClick={trip.retrySend}>
                  重试
                </button>
              </Banner>
            )}
            {trip.recordedHint && (
              <p className="guide">
                {trip.recordedHint}。之后可以说「给这趟旅行做本手账」。
                <button type="button" className="link" onClick={() => void trip.undoRecord()}>
                  撤销
                </button>
              </p>
            )}
            {trip.factPreview && (
              <article>
                <p className="guide">旅行原话更正预览</p>
                <div className="compare">
                  <small>当前</small>
                  {trip.factPreview.before}
                </div>
                <div className="compare new">
                  <small>修改后</small>
                  {trip.factPreview.after}
                </div>
                <div className="actions">
                  <button type="button" className="primary" onClick={() => void trip.confirmFact()}>
                    确认更正
                  </button>
                  <button type="button" className="ghost" onClick={trip.dismissFact}>
                    取消
                  </button>
                </div>
              </article>
            )}
            {trip.questAsk && (
              <article>
                <p className="guide">{trip.questAsk.action === "complete" ? "确认完成这次奇遇？完成不等于放入手账。" : "把这次奇遇写进手账？完成记录会保留。"}</p>
                <p>{trip.questAsk.prompt}</p>
                <div className="actions">
                  <button type="button" className="primary" onClick={() => void trip.confirmQuestAsk()}>
                    确认
                  </button>
                  <button type="button" className="ghost" onClick={trip.dismissQuestAsk}>
                    取消
                  </button>
                </div>
              </article>
            )}
            {(trip.pendingProposal || trip.pendingJournal) && (
              <p className="guide pending-reason" data-pending-reason="1">
                {trip.pendingProposal && trip.pendingJournal
                  ? "刚才两项都还在：改期和手账各自待确认，确认前不会改动行程、授权或成书。"
                  : trip.pendingProposal
                    ? "刚才的改期还在等待确认，确认前不会改动行程。"
                    : "刚才的手账提案还在等待确认，确认前不会授权或成书。"}
              </p>
            )}
            {trip.pendingProposal && (
              <article className="pending-card" data-pending-card="plan">
                <p className="guide">{trip.pendingJournal ? "待确认 1/2 · " : ""}行程改动预览 · 确认前计划不变</p>
                <p>{trip.pendingProposal.summary}</p>
                <p className="guide">可以点“确认调整”，也可以直接回复“确认”；不想要就回复“先不改”。</p>
                <div className="actions">
                  <button type="button" className="primary" onClick={() => trip.confirmRelief()}>
                    确认调整
                  </button>
                  <button type="button" className="ghost" onClick={() => void trip.keepProposal()}>
                    先不改
                  </button>
                </div>
              </article>
            )}
            {trip.pendingJournal && (
              <article className="pending-card" data-pending-card="journal">
                <p className="guide">
                  {trip.pendingProposal ? "待确认 2/2 · " : ""}
                  {trip.pendingJournal.grant_done || trip.pendingJournal.book_failed ? "已加入素材，手账还没生成" : "手账提案 · 确认前不会授权或成书"}
                </p>
                <p>{trip.pendingJournal.summary}</p>
                {trip.pendingJournal.grant_done || trip.pendingJournal.book_failed ? (
                  <>
                    <p className="guide">授权已提交，但成书失败。系统不会自动重试；你可以主动重试，重试前会重新核对来源和权限。</p>
                    <div className="actions">
                      <button type="button" className="primary" onClick={() => void trip.confirmJournalCard()}>
                        重试生成手账
                      </button>
                      <button type="button" className="ghost" onClick={() => trip.setPage("records")}>
                        查看授权
                      </button>
                    </div>
                  </>
                ) : (
                  <div className="actions">
                    <button type="button" className="primary" onClick={() => void trip.confirmJournalCard()}>
                      加入并生成
                    </button>
                    <button type="button" className="ghost" onClick={() => void trip.rejectJournalCard()}>
                      先不加入
                    </button>
                  </div>
                )}
              </article>
            )}
            {trip.journalPreview && trip.journalPreview.moments.length > 0 && (
              <article className="pending-card" data-pending-card="journal-preview">
                <p className="guide">手账素材预览 · 确认前不会生成正式手账</p>
                <div className="suggestion-list">
                  {trip.journalPreview.moments.map((item, index) => (
                    <div key={`${index}-${item.quote || item.summary || ""}`} className="suggestion-item">
                      <span>{item.quote || item.summary || ""}</span>
                    </div>
                  ))}
                </div>
                <div className="actions">
                  <button type="button" className="primary" onClick={() => trip.send("写入手账")}>
                    写入手账
                  </button>
                  <button type="button" className="ghost" onClick={() => trip.send("先不写手账")}>
                    先不写
                  </button>
                </div>
              </article>
            )}
            {trip.journalId && trip.book && (
              <p className="guide">
                手账已生成。
                <button type="button" className="link" onClick={() => trip.openFragment()}>
                  查看手账
                </button>
              </p>
            )}
            {trip.patchPreview && (
              <article>
                <p className="guide">手账展示层预览 · 原话不变</p>
                <div className="compare">
                  <small>当前</small>
                  {trip.patchPreview.before.content || trip.patchPreview.before.page_title}
                </div>
                <div className="compare new">
                  <small>修改后</small>
                  {trip.patchPreview.after.content || trip.patchPreview.after.page_title}
                </div>
                <div className="actions">
                  <button type="button" className="primary" onClick={() => void trip.confirmPatch()}>
                    确认改这一页
                  </button>
                  <button type="button" className="ghost" onClick={trip.dismissPatch}>
                    取消
                  </button>
                </div>
              </article>
            )}
          </div>
          <div className="composer">
            <div className="shortcuts">
              {prompts.map((prompt) => (
                <button key={prompt} type="button" onClick={() => trip.send(prompt)}>
                  {prompt}
                </button>
              ))}
            </div>
            <form
              onSubmit={(event) => {
                event.preventDefault();
                trip.send();
              }}
            >
              <button type="button" className="ghost mini" aria-label="附图" onClick={() => fileRef.current?.click()}>
                图
              </button>
              <input
                ref={fileRef}
                type="file"
                accept="image/*"
                hidden
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (!file) return;
                  const reader = new FileReader();
                  reader.onload = () => trip.setAttachment(String(reader.result));
                  reader.readAsDataURL(file);
                }}
              />
              <textarea
                id="ask"
                ref={inputRef}
                aria-label="和伴侣聊天"
                value={trip.draft}
                onChange={(event) => trip.setDraft(event.target.value)}
                rows={1}
                placeholder="说说刚才的发现，或告诉我哪里要改…"
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    trip.send();
                  }
                }}
              />
              <button className="primary" type="submit" aria-label="发送">
                <Icon name="plane" />
              </button>
            </form>
            {trip.attachment && <img src={trip.attachment} alt="待发送的照片" style={{ marginTop: 8, height: 48, borderRadius: 10 }} />}
            {trip.connected && trip.live && (
              <label className="guide" style={{ display: "flex", gap: 8, marginTop: 8 }}>
                <input type="checkbox" checked={trip.captureOn} onChange={(event) => void trip.setCaptureOn(event.target.checked)} />
                随行记录
              </label>
            )}
          </div>
        </section>
        <aside className="rail-right">
          <section className="itinerary panel">
            <div className="pano">
              <div>
                <h2>{trip.tripTitle}</h2>
                <p>{trip.tripDates}</p>
              </div>
            </div>
            <div className="pad">
              <div className="split">
                <h3>
                  <Icon name="route" /> 完整行程
                </h3>
                <button type="button" className="link" onClick={openAgenda}>
                  全部行程 <Icon name="open" />
                </button>
              </div>
              {trip.activities.some((item) => item.status !== "cancelled") ? (
                <ItineraryPreview
                  activities={trip.activities}
                  legs={trip.itineraryLegs}
                  dates={trip.planDates}
                  compact
                />
              ) : (
                <p className="guide">
                  {trip.surfaceState === "loading" ? "正在载入行程" : trip.surfaceState === "error" ? "行程没有载入" : "行程还空着。可以新建行程，也可以先聊天。"}
                </p>
              )}
            </div>
          </section>
          {trip.connected && trip.expenseSummary && (
            <CostRail summary={trip.expenseSummary} />
          )}
          <QuestRail onDetail={openQuest} />
        </aside>
      </div>
      {questOpen && (
        <QuestDetail
          onClose={() => {
            setQuestOpen(false);
            restoreChat();
          }}
        />
      )}
    </Shell>
  );
}

function QuestRail({ onDetail }: { onDetail: () => void }) {
  const trip = useTrip();
  const quest = trip.liveQuest;
  const status = quest ? questState[quest.state] || quest.state : "空着";
  return (
    <section className="quest">
      <div className="split">
        <b className="meta">今日奇遇　/　{status}</b>
        <button type="button" className="link" onClick={onDetail}>
          详情 <Icon name="open" />
        </button>
      </div>
      {quest ? (
        <>
          <div className="qmain">
            {trip.questMode === "game" ? <img className="medal" src="/badges/camera.png" alt="" width={66} height={66} /> : (
            <span className="face">
              <Icon name="star" />
            </span>
            )}
            <div>
              <h3>{quest.prompt}</h3>
              <small>
                约 {quest.minutes} 分钟　·　原地　·　¥{(quest.extra_cost_fen / 100).toFixed(0)}
              </small>
            </div>
          </div>
          <p className="desc">按上面的说明做即可。完成和加入手账分开决定，不会自动标记到访。</p>
          <div className="actions">
            {quest.state === "offered" ? (
              <>
                <button type="button" className="primary mini" onClick={() => void trip.acceptLiveQuest()}>
                  接受
                </button>
                <button type="button" className="ghost mini" onClick={() => void trip.skipLiveQuest()}>
                  跳过
                </button>
              </>
            ) : quest.state !== "done" && quest.state !== "skipped" ? (
              <>
                <button type="button" className="primary mini" onClick={() => trip.setQuestAsk({ action: "complete", quest_id: quest.quest_id, prompt: quest.prompt })}>
                  完成奇遇
                </button>
                <button type="button" className="ghost mini" onClick={() => void trip.skipLiveQuest()}>
                  跳过
                </button>
              </>
            ) : (
              <button type="button" className="ghost mini" onClick={() => trip.setPage("records")}>
                查看记录
              </button>
            )}
          </div>
        </>
      ) : (
        <>
          {trip.badges.some((item) => item.rule_id === "street_observer" && item.earned) && (
            <p className="desc">街角观察员已经点亮。</p>
          )}
          <p className="desc">现在没有合适的奇遇。可以先休息，或继续聊天。</p>
        </>
      )}
    </section>
  );
}

function QuestDetail({ onClose }: { onClose: () => void }) {
  const trip = useTrip();
  const quest = trip.liveQuest;
  const [note, setNote] = useState(trip.cafeNote);
  return (
    <Modal title="奇遇详情" onClose={onClose}>
      {quest ? (
        <>
          <div className="row">
            <span className="face">
              <Icon name="star" />
            </span>
            <div>
              <h3>{quest.prompt}</h3>
              <small>
                约 {quest.minutes} 分钟　·　原地　·　免费　·　无需拍照
              </small>
            </div>
          </div>
          <p>任务条件按现场说明完成即可。有效期为当前停留。完成不等于加入手账，也不自动记到访。</p>
          <label>
            旅行小记 <small>可留空，确认后收进本次旅行记录</small>
            <textarea className="note" maxLength={80} value={note} onChange={(event) => { setNote(event.target.value); trip.setCafeNote(event.target.value); }} placeholder="留下一句自己的观察…" />
          </label>
          <small>完成和加入手账可以分开决定。</small>
          <div className="actions">
            {quest.state !== "done" && (
              <button
                type="button"
                className="primary"
                onClick={() => {
                  trip.setQuestAsk({ action: "complete", quest_id: quest.quest_id, prompt: quest.prompt });
                  onClose();
                }}
              >
                确认完成
              </button>
            )}
            <button
              type="button"
              className="soft"
              onClick={() => {
                trip.setQuestAsk({ action: "join", quest_id: quest.quest_id, prompt: note || quest.prompt });
                onClose();
              }}
            >
              {quest.state === "done" ? "加入手账" : "完成并加入手账"}
            </button>
            {quest.state !== "done" && (
              <button type="button" className="link" onClick={() => { void trip.skipLiveQuest(); onClose(); }}>
                跳过
              </button>
            )}
          </div>
        </>
      ) : (
        <p>现在没有进行中的奇遇。</p>
      )}
    </Modal>
  );
}


function CostRail({ summary }: { summary: NonNullable<ReturnType<typeof useTrip>["expenseSummary"]> }) {
  const spent = summary.spent_fen / 100;
  const planned = summary.planned_fen / 100;
  const budget = summary.budget_fen > 0 ? summary.budget_fen / 100 : null;
  const remaining = summary.remaining_fen === null ? null : summary.remaining_fen / 100;
  const items = (summary.items || []).filter((item) => item.active);
  const recent = items.slice(-3).reverse();
  return (
    <section className="cost-rail">
      <div className="split">
        <h3>花销</h3>
        <span className="guide">预算 {budget === null ? "未设置" : `¥${budget}`}</span>
      </div>
      <div className="cost-grid">
        <div>
          <small>计划消费</small>
          <b>¥{planned}</b>
        </div>
        <div>
          <small>已消费</small>
          <b>¥{spent}</b>
        </div>
        <div>
          <small>预算剩余</small>
          <b>{remaining === null ? "不限" : `¥${remaining}`}</b>
        </div>
      </div>
      {recent.length > 0 && (
        <ul className="cost-list">
          {recent.map((item) => (
            <li key={item.expense_id}>
              <span>
                {item.title}
                <small>{item.category}</small>
              </span>
              <b>¥{item.amount_fen / 100}</b>
            </li>
          ))}
        </ul>
      )}
      {recent.length === 0 && <p className="guide" style={{ marginTop: 6 }}>还没有消费记录。</p>}
    </section>
  );
}
