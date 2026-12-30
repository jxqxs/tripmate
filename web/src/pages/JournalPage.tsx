import { useEffect, useRef, useState } from "react";
import { Banner, Shell } from "../components/Chrome";
import { Icon } from "../components/icons";
import { JournalComposer } from "../components/JournalComposer";
import { Modal } from "../components/Modal";
import { LAYOUTS } from "../composer";
import { useTrip } from "../state/store";

export function JournalPage() {
  const trip = useTrip();
  const fileRef = useRef<HTMLInputElement>(null);
  const pickMode = useRef<"add" | "replace">("add");
  const [more, setMore] = useState(false);
  const [evidence, setEvidence] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const pageRefs = trip.book?.pages[trip.bookIndex]?.refs || [];
  const evidenceItems = trip.tripMoments.filter((item) => !pageRefs.length || pageRefs.includes(item.id));
  const title = trip.book?.book_title || trip.story.pageTitle || (trip.live ? "今日手账" : "当时的手账");
  const pageTitle = trip.book?.pages[trip.bookIndex]?.title || trip.story.pageTitle || "这一页";
  const pageCount = trip.book?.page_count || 0;
  useEffect(() => {
    if (trip.connected) void trip.loadMoments();
  }, [trip.connected, trip.currentTripId, trip.book?.page_count]);
  useEffect(() => {
    if (trip.connected && trip.currentTripId && !trip.book) void trip.reloadJournal();
  }, [trip.connected, trip.currentTripId, trip.book]);
  return (
    <Shell fixed>
      <div className="reader">
        <div className="bar">
          <h2>{title}</h2>
          <div className="toolbar">
            {trip.live ? (
              <button type="button" className="mini soft" onClick={() => trip.setPage("companion")}>
                聊天修改
              </button>
            ) : (
              <button type="button" className="mini ghost" onClick={() => trip.setPage("records")}>
                回到记录
              </button>
            )}
            <button type="button" className="mini ghost" onClick={trip.saveJournal}>
              收进记录
            </button>
            <button type="button" className="mini primary" onClick={() => void trip.exportJournal(1)}>
              导出本页
            </button>
            <button type="button" className="mini ghost" onClick={() => void trip.exportJournal(2)}>
              导出 2×
            </button>
          </div>
        </div>
        {trip.journalState === "loading" && <Banner>正在打开这本手账</Banner>}
        {trip.journalState === "error" && (
          <Banner tone="warn">
            手账没有读出来。
            <button type="button" className="link" onClick={() => void trip.reloadJournal()}>
              重试
            </button>
          </Banner>
        )}
        {trip.connected && trip.live && trip.journalState === "empty" && !trip.book && (
          <div className="blank panel">
            <p>这趟还没有手账。</p>
            <button type="button" className="primary" disabled={trip.generateBusy || !trip.currentTripId} onClick={() => void trip.generateBook()}>
              {trip.generateBusy ? "正在做成手账…" : "生成这次旅行的手账"}
            </button>
          </div>
        )}
        <input
          ref={fileRef}
          type="file"
          accept="image/jpeg,image/png,image/webp"
          multiple
          hidden
          onChange={(event) => {
            const files = event.target.files ? Array.from(event.target.files) : [];
            event.target.value = "";
            if (!files.length) return;
            void (pickMode.current === "replace" ? trip.replacePhotos(files) : trip.addPhotos(files));
          }}
        />
        <div
          className="stage"
          data-journal-ready={trip.book ? "1" : "0"}
          data-journal-id={trip.journalId || ""}
          data-journal-revision={String(trip.journalRevision || "")}
          data-page-id={trip.book?.pages[trip.bookIndex]?.page_id || ""}
          data-active-section={trip.activeSectionId || ""}
        >
          {trip.book && (
            <p className="sr-only">
              {(trip.story.sections || [])
                .map((section) => `${section.title || ""} ${section.content || section.originalText || ""}`)
                .join(" ")}
            </p>
          )}
          <button type="button" className="ico ghost" aria-label="上一页" disabled={trip.bookIndex <= 0} onClick={() => trip.setBookPage(trip.bookIndex - 1)}>
            <Icon name="left" />
          </button>
          {trip.book ? (
            <JournalComposer
              key={trip.sheetKey}
              compact={!more}
              reader
              onPickPhoto={(sectionId) => {
                trip.setActiveSectionId(sectionId);
                pickMode.current = "add";
                fileRef.current?.click();
              }}
            />
          ) : (
            <div className="blank panel">{trip.journalState === "error" ? "手账没有读出来。" : "还没有手账。"}</div>
          )}
          <button type="button" className="ico ghost" aria-label="下一页" disabled={!trip.book || trip.bookIndex >= pageCount - 1} onClick={() => trip.setBookPage(trip.bookIndex + 1)}>
            <Icon name="right" />
          </button>
        </div>
        <div className="pager">
          <button type="button" className="ico ghost" aria-label="上一页" disabled={trip.bookIndex <= 0} onClick={() => trip.setBookPage(trip.bookIndex - 1)}>
            <Icon name="left" />
          </button>
          <b>{trip.book ? pageTitle : "还没有手账"}</b>
          <span>{trip.book ? `${trip.bookIndex + 1} / ${pageCount}` : "空"}</span>
          <button type="button" className="ico ghost" aria-label="下一页" disabled={!trip.book || trip.bookIndex >= pageCount - 1} onClick={() => trip.setBookPage(trip.bookIndex + 1)}>
            <Icon name="right" />
          </button>
          <button type="button" className="link" onClick={() => setEvidence((open) => !open)}>
            查看依据
          </button>
          <button type="button" className="link" onClick={() => setMore((open) => !open)}>
            {more ? "收起更多" : "更多"}
          </button>
          {trip.live && trip.book && trip.book.page_count > 1 && (
            <>
              <button type="button" className="link" disabled={trip.bookIndex <= 0} onClick={() => void trip.moveBookPage(-1)}>
                移到前一页
              </button>
              <button type="button" className="link" disabled={trip.bookIndex >= pageCount - 1} onClick={() => void trip.moveBookPage(1)}>
                移到后一页
              </button>
            </>
          )}
        </div>
        <div className="footnote">点插画补照片，也可以保留原样。</div>
        {evidence && (
          <section className="panel" style={{ width: "min(100%,830px)", padding: 18 }}>
            <h3>这页的旅行原话</h3>
            {evidenceItems.map((item) => (
              <p key={item.id}>{item.quote || item.summary}</p>
            ))}
            {!evidenceItems.length && <p className="guide">这一页还没有可核对的原话。</p>}
            <button type="button" className="soft" onClick={() => trip.setPage("records")}>
              去旅行记录
            </button>
          </section>
        )}
        {more && trip.live && (
          <div className="panel" style={{ width: "min(100%,830px)", padding: 18, display: "grid", gap: 12 }}>
            <label className="block text-sm" htmlFor="page-title">
              整页总标题（可空）
            </label>
            <input id="page-title" value={trip.story.pageTitle} onChange={(event) => trip.patchStory({ ...trip.story, pageTitle: event.target.value.slice(0, 12) })} />
            {trip.story.sections.map((section, index) => (
              <article key={section.id} className="compare">
                <p className="guide">
                  片段 {index + 1}
                  {section.locked ? " · 已锁定" : ""} · {LAYOUTS.find((item) => item.id === section.layout)?.name}
                </p>
                <textarea value={section.originalText} onChange={(event) => trip.updateSection(section.id, { originalText: event.target.value, showPolished: false })} rows={3} className="note" />
                <input value={section.title} onChange={(event) => trip.updateSection(section.id, { title: event.target.value.slice(0, 10), showPolished: true })} placeholder="标题" />
                <textarea value={section.content} onChange={(event) => trip.updateSection(section.id, { content: event.target.value.slice(0, 80), showPolished: true })} rows={3} className="note" placeholder="正文" />
                {section.photoIds.length > 0 && (
                  <div className="actions">
                    <label>
                      取景左右
                      <input
                        aria-label="取景左右"
                        type="range"
                        min={0}
                        max={100}
                        value={Math.round(((section.crop?.x ?? 0.5) * 100))}
                        onChange={(event) => trip.updateSection(section.id, { crop: { x: Number(event.target.value) / 100, y: section.crop?.y ?? 0.5, zoom: section.crop?.zoom ?? 1 } })}
                      />
                    </label>
                    <label>
                      取景上下
                      <input
                        aria-label="取景上下"
                        type="range"
                        min={0}
                        max={100}
                        value={Math.round(((section.crop?.y ?? 0.5) * 100))}
                        onChange={(event) => trip.updateSection(section.id, { crop: { x: section.crop?.x ?? 0.5, y: Number(event.target.value) / 100, zoom: section.crop?.zoom ?? 1 } })}
                      />
                    </label>
                    <label>
                      取景缩放
                      <input
                        aria-label="取景缩放"
                        type="range"
                        min={100}
                        max={300}
                        value={Math.round(((section.crop?.zoom ?? 1) * 100))}
                        onChange={(event) => trip.updateSection(section.id, { crop: { x: section.crop?.x ?? 0.5, y: section.crop?.y ?? 0.5, zoom: Number(event.target.value) / 100 } })}
                      />
                    </label>
                  </div>
                )}
                <div className="actions">
                  <button type="button" className="mini ghost" onClick={() => trip.lockSection(section.id)}>
                    {section.locked ? "解锁" : "锁定"}
                  </button>
                  <button type="button" className="mini ghost" disabled={trip.polishBusy} onClick={() => void trip.polishSection(section.id)}>
                    润色这一段
                  </button>
                  <button type="button" className="mini ghost" onClick={() => trip.cycleSectionLayout(section.id)}>
                    换局部排版
                  </button>
                </div>
              </article>
            ))}
            <div className="actions">
              <button
                type="button"
                className="ghost"
                onClick={() => {
                  pickMode.current = "add";
                  fileRef.current?.click();
                }}
              >
                添加照片
              </button>
              <button type="button" className="ghost" onClick={trip.addSection}>
                添加段落
              </button>
              <button type="button" className="ghost" disabled={pageCount <= 1} onClick={() => setConfirmDelete(true)}>
                删除本页
              </button>
              <button type="button" className="ghost" onClick={trip.regroupUnlocked}>
                重排未锁定
              </button>
              <button type="button" className="primary" onClick={trip.saveJournal}>
                {trip.savedJournal ? "已保存" : "保存"}
              </button>
            </div>
          </div>
        )}
        {confirmDelete && (
          <Modal title="删除这一页" onClose={() => setConfirmDelete(false)}>
            <p>
              将删除手账当前这一页{pageTitle ? `「${pageTitle}」` : ""}，旅行记录仍会保留；删除后会写入新版本，不能自动恢复。
            </p>
            <div className="actions">
              <button
                type="button"
                className="primary"
                onClick={() => {
                  setConfirmDelete(false);
                  void trip.deleteBookPage();
                }}
              >
                确认删除
              </button>
              <button type="button" className="ghost" onClick={() => setConfirmDelete(false)}>
                取消
              </button>
            </div>
          </Modal>
        )}
        {trip.exportWarning && <Banner tone="warn">{trip.exportWarning}</Banner>}
      </div>
    </Shell>
  );
}
