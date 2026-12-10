-- metrics.db maintenance. Run from the single writer, each block in its own
-- transaction. Named parameters:
--   :now          current unix time
--   :raw_keep     seconds of raw samples to keep   (e.g. 7 days  = 604800)
--   :hour_keep    seconds of 1h rollups to keep    (e.g. 90 days = 7776000)
-- 1d rollups are kept indefinitely.

-- 1. Raw -> 1h. Rolls every complete hour since the last run.
INSERT INTO rollup_1h (series_id, ts, vmin, vavg, vmax, n)
SELECT series_id, ts - (ts % 3600), MIN(value), AVG(value), MAX(value), COUNT(value)
FROM sample_raw
WHERE ts >= (SELECT done_to FROM rollup_state WHERE tier = '1h')
  AND ts <  (:now - (:now % 3600))
GROUP BY series_id, ts - (ts % 3600)
ON CONFLICT (series_id, ts) DO UPDATE SET
  vmin = excluded.vmin, vavg = excluded.vavg, vmax = excluded.vmax, n = excluded.n;

UPDATE rollup_state SET done_to = (:now - (:now % 3600)) WHERE tier = '1h';

-- 2. 1h -> 1d. vavg is weighted by sample count so short hours do not skew it.
INSERT INTO rollup_1d (series_id, ts, vmin, vavg, vmax, n)
SELECT series_id, ts - (ts % 86400), MIN(vmin), SUM(vavg * n) / NULLIF(SUM(n), 0), MAX(vmax), SUM(n)
FROM rollup_1h
WHERE ts >= (SELECT done_to FROM rollup_state WHERE tier = '1d')
  AND ts <  (:now - (:now % 86400))
GROUP BY series_id, ts - (ts % 86400)
ON CONFLICT (series_id, ts) DO UPDATE SET
  vmin = excluded.vmin, vavg = excluded.vavg, vmax = excluded.vmax, n = excluded.n;

UPDATE rollup_state SET done_to = (:now - (:now % 86400)) WHERE tier = '1d';

-- 3. Prune. Only deletes what has already been rolled up.
DELETE FROM sample_raw
WHERE ts < MIN(:now - :raw_keep, (SELECT done_to FROM rollup_state WHERE tier = '1h'));

DELETE FROM rollup_1h
WHERE ts < MIN(:now - :hour_keep, (SELECT done_to FROM rollup_state WHERE tier = '1d'));
