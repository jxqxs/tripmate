-- 记账扩展：支持计划外自由消费（slot 可空）与消费标题/分类。
ALTER TABLE app.trip_expenses ALTER COLUMN slot DROP NOT NULL;
ALTER TABLE app.trip_expenses ADD COLUMN IF NOT EXISTS title text NOT NULL DEFAULT '';
ALTER TABLE app.trip_expenses ADD COLUMN IF NOT EXISTS category text NOT NULL DEFAULT '其他';
GRANT SELECT, INSERT, UPDATE, DELETE ON app.trip_expenses TO tripmate;
