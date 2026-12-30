-- R13 会话记忆与多轮任务连续性：结构化摘要字段，保留原有 summarise 表与 covered_seq。
ALTER TABLE app.summaries ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'fold';
ALTER TABLE app.summaries ADD COLUMN IF NOT EXISTS payload jsonb;

CREATE INDEX IF NOT EXISTS summaries_thread_seq_idx
    ON app.summaries (environment, thread_id, covered_seq);
