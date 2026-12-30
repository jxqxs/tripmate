# 成品测试（按模块依次执行）

测试文件按最终产品模块排序，位于 `tests/product/`。`pytest` 会按文件名前缀顺序执行：

```bash
python -m pytest tests/product -v
```

- 仅使用本地隔离的 PostgreSQL/Redis 与 fixture 传输，不访问真实模型或外部服务。
- 测试输出写入 `var/test-artifacts/`（已忽略）。
- `tests/fixtures/n48-reference.jsonl` 是只读观察用例的固定参照数据。

## 顺序与模块对应

| 文件 | 被测模块/能力 |
|---|---|
| `test_01_config_and_health.py` | `app/core`、`app/main.py`、配置与健康检查 |
| `test_02_storage_accounts_trips.py` | `app/db`、`app/services/accounts.py`、`app/services/trips.py`、缓存与幂等 |
| `test_03_ai_gateway_ledger.py` | `app/ai` 网关、传输、额度与失败记账 |
| `test_04_companion_reply.py` | `app/agents/companion` 角色、静默与提醒 |
| `test_05_retrieval_and_citations.py` | `app/retrieval`、来源引用与撤销 |
| `test_06_evals_rag50.py` | 检索评测与隔离 |
| `test_07_memory_preferences.py` | `app/memory` 偏好与记忆 |
| `test_08_tools_and_queries.py` | `app/tools` 天气/地点/券查询与故障注入 |
| `test_09_tuniu_oauth.py` | `app/oauth` 途牛授权、查询与回调 |
| `test_10_tool_contracts.py` | 工具 T05–T10 契约与阻断项 |
| `test_11_plans_and_versions.py` | `app/services/plans.py` 提案、版本、确认与窗口 |
| `test_12_quests_and_badges.py` | `app/services/quests.py`、成就与任务 |
| `test_13_media_and_privacy.py` | `app/media`、`app/privacy` 授权、脱敏与删除 |
| `test_14_journal_book_export.py` | `app/journal` 成书、模板与导出 |
| `test_15_journal_compose.py` | 手账片段拆分与 compose v3 |
| `test_16_journal_omit_auth.py` | 手账素材移出与记录页授权 |
| `test_17_journal_capture.py` | 自然小记采集、命令句拦截 |
| `test_18_journal_revisions.py` | 空账号建行程、改期、改稿与双卡 |
| `test_19_journal_compile.py` | 成书编译、必写与容量 |
| `test_20_journal_memory.py` | 手账记忆、撤销与发生日拆分 |
| `test_21_journal_reader.py` | 成书引用回查原话 |
| `test_22_journal_tools.py` | `journal_record` / `journal_recall` / `journal_generate` 工具循环 |
| `test_23_journal_story.py` | V3/V4 成书、改稿、奇遇与成就册 |
| `test_24_journal_companion.py` | 成就隐私、来源回查、移出与撤销 |
| `test_25_route_recommend.py` | `app/r9/recommend.py` 与 `app/services/route_recommend.py` |
| `test_26_loop_speech_acts.py` | `app/agents/loop` 言语行为、焦点与来源授权 |
| `test_27_loop_decode_validation.py` | 共享校验、严格解码与注入对照 |
| `test_28_loop_source_binding.py` | 来源绑定、页段顺序与待决极性 |
| `test_29_loop_readonly.py` | 只读观察与规则外发为零 |
| `test_30_loop_pending_rules.py` | 授权范围、改期、跨日与事件映射 |
| `test_31_loop_journal_sections.py` | 页名/段名分离、重试与事件序列 |
| `test_32_loop_readonly_tools.py` | R7 只读工具循环与写入隔离 |
| `test_33_loop_recovery.py` | R10.1 失败复现、单次补读与焦点安全 |
| `test_34_loop_turns.py` | R8 伴侣入口与 `/turns` |
| `test_35_loop_companion_cards.py` | R9 自然小记、双卡与成书失败恢复 |
| `test_36_loop_route_turns.py` | R9 偏好检索、路线推荐与五类反例 |
| `test_37_loop_recommend_copy.py` | 推荐文案标题与折叠权衡 |
| `test_38_loop_quota_window.py` | 返程窗口、账本预占与失败重启上限 |
| `test_39_final_acceptance.py` | M11 最终验收（记录、重放、隔离与备份） |
| `test_40_loop_p0_and_versions.py` | P0 凭据隔离、版本冲突与双卡独立确认 |
| `test_41_loop_cards_concurrency.py` | R11.1 字段级合并、严格版本与并发冲突 |
| `test_42_journeys_u01_u06.py` | U01–U06 端到端用户路径 |
| `test_43_eval_capacity.py` | fixture 并发容量（1/5/10 路） |
| `test_44_eval_notices_trial.py` | 告知、试用准备与隐私 |
| `test_45_eval_restore.py` | 数据库备份恢复演练 |
