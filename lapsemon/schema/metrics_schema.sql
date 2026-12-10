-- metrics.db schema: time series, replacing LibreNMS's RRD files.
-- Not from LibreNMS. One writer process; readers use WAL snapshots.
--
-- ts is INTEGER unix seconds, UTC, aligned to the poll interval by the poller.
-- Counters are stored as per-second rates (computed by the poller from the
-- previous sample, as RRD COUNTER/DERIVE does). Gauges are stored as read.

PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

-- One row per graphable value. entity_type/entity_id point into state.db:
--   'port'      -> ports.port_id          metric: ifHCInOctets, ifInErrors, ...
--   'sensor'    -> sensors.sensor_id      metric: sensor_class
--   'processor' -> processors.processor_id
--   'mempool'   -> mempools.mempool_id
--   'storage'   -> storage.storage_id
--   'bgp'       -> bgpPeers.bgpPeer_id    metric: bgpPeerInUpdates, ...
--   'bgp_afi'   -> bgpPeers_cbgp row      metric: AcceptedPrefixes, ...
--   'device'    -> devices.device_id      metric: uptime, ping_rtt, poller_time
CREATE TABLE IF NOT EXISTS series (
  series_id    INTEGER PRIMARY KEY,
  device_id    INTEGER NOT NULL,
  entity_type  TEXT    NOT NULL,
  entity_id    INTEGER NOT NULL,
  metric       TEXT    NOT NULL,
  kind         TEXT    NOT NULL DEFAULT 'gauge' CHECK (kind IN ('gauge','counter')),
  unit         TEXT,
  created      INTEGER NOT NULL DEFAULT (unixepoch()),
  UNIQUE (entity_type, entity_id, metric)
);
CREATE INDEX IF NOT EXISTS ix_series_device ON series (device_id);

-- Raw samples at poll resolution. Clustered on (series_id, ts): a graph query
-- is one contiguous range scan, and there is no separate rowid b-tree.
CREATE TABLE IF NOT EXISTS sample_raw (
  series_id INTEGER NOT NULL,
  ts        INTEGER NOT NULL,
  value     REAL,
  PRIMARY KEY (series_id, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS rollup_1h (
  series_id INTEGER NOT NULL,
  ts        INTEGER NOT NULL,   -- start of the hour
  vmin      REAL,
  vavg      REAL,
  vmax      REAL,
  n         INTEGER NOT NULL,
  PRIMARY KEY (series_id, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS rollup_1d (
  series_id INTEGER NOT NULL,
  ts        INTEGER NOT NULL,   -- start of the UTC day
  vmin      REAL,
  vavg      REAL,
  vmax      REAL,
  n         INTEGER NOT NULL,
  PRIMARY KEY (series_id, ts)
) WITHOUT ROWID;

-- High-water marks so rollups resume after a restart.
CREATE TABLE IF NOT EXISTS rollup_state (
  tier     TEXT PRIMARY KEY CHECK (tier IN ('1h','1d')),
  done_to  INTEGER NOT NULL DEFAULT 0   -- everything before this ts is rolled up
);
INSERT OR IGNORE INTO rollup_state (tier, done_to) VALUES ('1h', 0), ('1d', 0);
