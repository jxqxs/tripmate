import { useEffect, useState } from "react";
import { fetchNotices, type NoticeDoc } from "../api";
import { Icon } from "../components/icons";
import { useTrip } from "../state/store";

export function LoginPage() {
  const trip = useTrip();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [ack, setAck] = useState(false);
  const [notice, setNotice] = useState<NoticeDoc | null>(trip.notice);
  const [error, setError] = useState("");
  useEffect(() => {
    if (notice) return;
    fetchNotices()
      .then(setNotice)
      .catch(() => setError("告知暂时读不到，请稍后重试。"));
  }, [notice]);
  return (
    <main className="login-wrap">
      <section className="login-card">
        <p className="brand" style={{ marginBottom: 8 }}>
          <span className="brandmark">
            <Icon name="compass" />
          </span>
          TripMate
        </p>
        <h1>受邀试用登录</h1>
        <p className="guide">未连接供应商也能改行程、写手账。不代订、不代扣、不承诺价格库存。</p>
        {notice && (
          <article className="compare" style={{ marginTop: 16 }}>
            <h2>使用与隐私告知</h2>
            <p>地图：{notice.map.display}</p>
            <p>
              字体：界面为 {notice.fonts.ui.map((item) => item.family).join("、")}（SIL OFL）。导出
              {notice.fonts.cjk_ready ? "使用本机已声明中文字体" : "目前缺中文字体，会标 FONT_MISSING"}。
            </p>
            <p>
              隐私：{notice.privacy.logs} {notice.privacy.delete}
            </p>
            <p>
              费用：生图默认关闭；若打开，单次最多 {notice.fees.art_max_fen} 分、{notice.fees.art_max_attempts} 次。{notice.fees.unknown_billing}
            </p>
            <p>
              试用：{notice.trial.script.slice(1).join(" → ")}
              {notice.scope.profile === "fixture" ? "。当前是受邀试用环境。" : notice.scope.profile === "live" ? "。当前连接正式服务。" : ""}
            </p>
            <small>{notice.privacy.google_fonts}</small>
          </article>
        )}
        <form
          className="vertical"
          onSubmit={async (event) => {
            event.preventDefault();
            setError("");
            if (!ack) {
              setError("请先确认已经阅读告知。");
              return;
            }
            try {
              await trip.signIn(username, password);
            } catch (err) {
              setError(err instanceof Error && err.message === "UNAUTHENTICATED" ? "用户名或口令不对。" : "现在登录不了。");
            }
          }}
        >
          <label htmlFor="username">用户名</label>
          <input id="username" autoComplete="username" value={username} onChange={(event) => setUsername(event.target.value)} />
          <label htmlFor="password">口令</label>
          <input id="password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} />
          <label className="guide">
            <input type="checkbox" checked={ack} onChange={(event) => setAck(event.target.checked)} /> 我已阅读地图、字体、隐私和费用告知，知道这是受邀试用。
          </label>
          {error && <p className="warn">{error}</p>}
          <button type="submit" className="primary">
            进入
          </button>
        </form>
        <button type="button" className="link" onClick={trip.enterDemo}>
          先看本地演示界面（不读写服务器）
        </button>
      </section>
    </main>
  );
}
