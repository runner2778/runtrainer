-- 0014 修复 has_samples 与实际采样表不一致的历史数据。
-- 成因：列表同步每轮都把 has_samples 写成 0（列表概要根本带不出采样信息），
-- 而 upsert 的「缺字段不覆盖」只看 None —— 0 是合法值，于是把详情回填过的 1
-- 冲回 0。行还在 activity_samples 里，标志却说没有，于是分段最好成绩
-- （ability 的近一年最佳）、best-effort 证据通道、运动员模型全部静默跳过这些跑，
-- 表现就是「近一年最佳读不到 10 公里里 17:25 的五公里分段」。
-- 采样表是唯一真相：有行即 1，无行即 0。入库侧已同步收口（upsert_activity）。
UPDATE activities SET has_samples = 1
 WHERE has_samples = 0
   AND EXISTS (SELECT 1 FROM activity_samples s WHERE s.activity_id = activities.id);
UPDATE activities SET has_samples = 0
 WHERE has_samples = 1
   AND NOT EXISTS (SELECT 1 FROM activity_samples s WHERE s.activity_id = activities.id);
