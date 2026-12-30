import { useEffect, useMemo, useState } from "react";
import { Modal, Shell } from "../components/Chrome";
import { Icon } from "../components/icons";
import { useTrip } from "../state/store";
import type { BadgeRule, QuestMode } from "../types";

const modes: { id: QuestMode; label: string }[] = [
  { id: "natural", label: "自然陪伴" },
  { id: "light", label: "轻度探索" },
  { id: "game", label: "游戏探索" },
];

const demoBadges: BadgeRule[] = [
  { id: "depart", rule_id: "first_departure", title: "初次启程", rule: "确认结束一次旅行", goal: 1, group: "journey", group_name: "旅途足迹", icon: "/badges/depart.png", count: 0, earned: false, status: "locked", progress: "0/1" },
  { id: "compass", rule_id: "compass", title: "城市漫游者", rule: "在三个不同城市确认到访", goal: 3, group: "journey", group_name: "旅途足迹", icon: "/badges/compass.png", count: 0, earned: false, status: "locked", progress: "0/3" },
  { id: "train", rule_id: "train", title: "坐上慢车", rule: "记录两次实际乘车的经历", goal: 2, group: "journey", group_name: "旅途足迹", icon: "/badges/train.png", count: 0, earned: false, status: "locked", progress: "0/2" },
  { id: "camera", rule_id: "street_observer", title: "街角观察员", rule: "完成五个不同的街景观察任务", goal: 5, group: "street", group_name: "城市观察", icon: "/badges/camera.png", count: 0, earned: false, status: "locked", progress: "0/5" },
  { id: "bridge", rule_id: "bridge", title: "桥上的风", rule: "完成两项不同的桥梁观察任务", goal: 2, group: "street", group_name: "城市观察", icon: "/badges/bridge.png", count: 0, earned: false, status: "locked", progress: "0/2" },
  { id: "moon", rule_id: "moon", title: "夜色收集者", rule: "在两个不同夜晚完成夜景奇遇", goal: 2, group: "street", group_name: "城市观察", icon: "/badges/moon.png", count: 0, earned: false, status: "locked", progress: "0/2" },
  { id: "coffee", rule_id: "coffee", title: "第一口香气", rule: "完成一次饮品短评奇遇", goal: 1, group: "taste", group_name: "在地风味", icon: "/badges/coffee.png", count: 0, earned: false, status: "locked", progress: "0/1" },
  { id: "dumpling", rule_id: "dumpling", title: "小笼侦探", rule: "完成一次当地小吃观察奇遇", goal: 1, group: "taste", group_name: "在地风味", icon: "/badges/dumpling.png", count: 0, earned: false, status: "locked", progress: "0/1" },
  { id: "market", rule_id: "market", title: "人间烟火", rule: "在两处不同的市集完成观察任务", goal: 2, group: "taste", group_name: "在地风味", icon: "/badges/market.png", count: 0, earned: false, status: "locked", progress: "0/2" },
  { id: "sunset", rule_id: "sunset_collector", title: "日落收藏家", rule: "在三个不同的已确认地点记录日落", goal: 3, group: "moment", group_name: "时光收藏", icon: "/badges/sunset.png", count: 0, earned: false, status: "locked", progress: "0/3" },
  { id: "blossom", rule_id: "blossom", title: "花期来信", rule: "在两个不同地点完成花草观察", goal: 2, group: "moment", group_name: "时光收藏", icon: "/badges/blossom.png", count: 0, earned: false, status: "locked", progress: "0/2" },
  { id: "journal", rule_id: "journal", title: "纸上旅行家", rule: "保存第一本有内容的旅行手账", goal: 1, group: "moment", group_name: "时光收藏", icon: "/badges/journal.png", count: 0, earned: false, status: "locked", progress: "0/1" },
];

const groups = [
  { id: "all", name: "全部成就", color: "#184e45" },
  { id: "journey", name: "旅途足迹", color: "#207764" },
  { id: "street", name: "城市观察", color: "#515594" },
  { id: "taste", name: "在地风味", color: "#b95728" },
  { id: "moment", name: "时光收藏", color: "#a64c54" },
];

export function QuestPage() {
  const trip = useTrip();
  const [category, setCategory] = useState("all");
  const [filter, setFilter] = useState<"all" | "got" | "collecting" | "open">("all");
  const [open, setOpen] = useState<BadgeRule>();
  useEffect(() => {
    if (trip.connected) void trip.loadBadges();
  }, [trip.connected, trip.questMode]);
  const wall = trip.connected ? trip.badges : demoBadges;
  const shown = useMemo(
    () =>
      wall.filter((item) => {
        if (category !== "all" && item.group !== category) return false;
        if (filter === "got") return item.earned;
        if (filter === "collecting") return !item.earned && item.count > 0;
        if (filter === "open") return item.count === 0;
        return true;
      }),
    [wall, category, filter],
  );
  const total = wall.length || 12;
  const earned = trip.connected ? trip.badgeEarned : wall.filter((item) => item.earned).length;
  if (trip.questMode !== "game") {
    return (
      <Shell>
        <div className="blank panel">
          <h1>奇遇收藏</h1>
          <p>当前为{modes.find((item) => item.id === trip.questMode)?.label}，任务仍在伴侣页。开启游戏探索可以查看成就。</p>
          <button type="button" className="primary" onClick={() => trip.setQuestMode("game")}>
            开启游戏探索
          </button>
        </div>
      </Shell>
    );
  }
  return (
    <Shell>
      <div className="walltop">
        <div>
          <small>TRIPMATE　 /　 COLLECTION</small>
          <h1>奇遇成就册</h1>
          <small>收集一路上的小发现</small>
        </div>
        <div className="pinwheel">
          <Icon name="compass" />
        </div>
        <div className="tally">
          <small>已点亮</small>
          <div className="count">
            {earned} <span>/ {total}</span>
          </div>
          <span className="meter">
            <i style={{ width: `${Math.min(100, (earned * 100) / total)}%` }} />
          </span>
        </div>
      </div>
      <div className="filters">
        {groups.map((group) => (
          <button key={group.id} type="button" className={category === group.id ? "active" : ""} onClick={() => setCategory(group.id)}>
            {group.name}
          </button>
        ))}
        <select aria-label="按解锁状态筛选" value={filter} onChange={(event) => setFilter(event.target.value as typeof filter)}>
          <option value="all">全部状态</option>
          <option value="got">已解锁</option>
          <option value="collecting">收集中</option>
          <option value="open">未解锁</option>
        </select>
      </div>
      {shown.length ? (
        <div className="badges">
          {shown.map((item) => {
            const cat = groups.find((group) => group.id === item.group);
            const stateName = item.earned ? "已解锁" : item.count ? "收集中" : "未解锁";
            return (
              <button
                key={item.id}
                type="button"
                className={`award ${item.earned ? "got" : "closed"}${item.count ? "" : " zero"}`}
                style={{ ["--group" as string]: cat?.color }}
                onClick={() => setOpen(item)}
              >
                <span className="meta">
                  <span>{item.group_name}</span>
                  <span className="token">
                    <Icon name={item.earned ? "check" : item.count ? "time" : "lock"} />
                    {stateName}
                  </span>
                </span>
                <img className="medal" src={item.icon} alt="" width={140} height={140} />
                <h3>{item.title}</h3>
                <p>{item.rule}</p>
                <span className="progress">
                  <span className="meter">
                    <i style={{ width: `${Math.min(100, (item.count * 100) / item.goal)}%` }} />
                  </span>
                  {item.count} / {item.goal}
                </span>
              </button>
            );
          })}
        </div>
      ) : (
        <div className="blank panel">
          这个分类暂时没有符合条件的成就。
          <br />
          <button type="button" className="link" onClick={() => setCategory("all")}>
            显示全部
          </button>
        </div>
      )}
      {open && (
        <Modal title={`${open.group_name} · 成就详情`} onClose={() => setOpen(undefined)}>
          <div className="center" style={{ ["--group" as string]: groups.find((group) => group.id === open.group)?.color }}>
            <img className="medal" src={open.icon} alt="" width={142} height={142} />
            <h2>{open.title}</h2>
            <p>{open.rule}</p>
            <span className="meter">
              <i style={{ width: `${Math.min(100, (open.count * 100) / open.goal)}%` }} />
            </span>
            <b>
              {open.count} / {open.goal}　{open.earned ? "已解锁" : open.count ? "收集中" : "未解锁"}
            </b>
          </div>
          <div className="vertical">
            {open.count > 0 && (
              <button
                type="button"
                className="primary"
                onClick={() => {
                  trip.openBadgeSources(open.id);
                  setOpen(undefined);
                }}
              >
                去记录页查看来源 <Icon name="arrow" />
              </button>
            )}
            <button
              type="button"
              className="ghost"
              onClick={() => {
                trip.setPage("companion");
                setOpen(undefined);
              }}
            >
              回到伴侣看当前任务
            </button>
          </div>
        </Modal>
      )}
    </Shell>
  );
}
