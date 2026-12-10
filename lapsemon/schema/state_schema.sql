-- state.db schema: ported from the LibreNMS MySQL schema by tools/mysql2sqlite.py
-- Source: librenms/database/schema/mysql-schema.sql @ 4abd981 (2026-12-09)
-- LibreNMS is GPL-3.0-or-later; this derived schema carries the same license.
-- Tables: 55
--
-- Per connection: PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;
-- Timestamps are TEXT, ISO-8601 UTC (CURRENT_TIMESTAMP format).
--
-- MySQL ON UPDATE current_timestamp() was dropped. The writer must set these on update:
--   devices_attribs: updated
--   sensors: lastupdate
--   state_translations: state_lastupdated

PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS "locations" (
  "id" INTEGER PRIMARY KEY,
  "location" TEXT NOT NULL,
  "lat" NUMERIC DEFAULT NULL,
  "lng" NUMERIC DEFAULT NULL,
  "timestamp" TEXT NOT NULL,
  "fixed_coordinates" INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_locations_location_unique" ON "locations" ("location");

CREATE TABLE IF NOT EXISTS "devices" (
  "device_id" INTEGER PRIMARY KEY,
  "inserted" TEXT NULL DEFAULT CURRENT_TIMESTAMP,
  "hostname" TEXT NOT NULL,
  "sysName" TEXT DEFAULT NULL,
  "display" TEXT DEFAULT NULL,
  "ip" BLOB DEFAULT NULL,
  "overwrite_ip" TEXT DEFAULT NULL,
  "community" TEXT DEFAULT NULL,
  "authlevel" TEXT DEFAULT NULL CHECK ("authlevel" IN ('noAuthNoPriv','authNoPriv','authPriv')),
  "authname" TEXT DEFAULT NULL,
  "authpass" TEXT DEFAULT NULL,
  "authalgo" TEXT DEFAULT NULL,
  "cryptopass" TEXT DEFAULT NULL,
  "cryptoalgo" TEXT DEFAULT NULL,
  "snmpver" TEXT NOT NULL DEFAULT 'v2c',
  "port" INTEGER NOT NULL DEFAULT 161,
  "transport" TEXT NOT NULL DEFAULT 'udp',
  "timeout" INTEGER DEFAULT NULL,
  "retries" INTEGER DEFAULT NULL,
  "snmp_disable" INTEGER NOT NULL DEFAULT 0,
  "bgpLocalAs" INTEGER DEFAULT NULL,
  "sysObjectID" TEXT DEFAULT NULL,
  "sysDescr" TEXT DEFAULT NULL,
  "sysContact" TEXT DEFAULT NULL,
  "version" TEXT DEFAULT NULL,
  "hardware" TEXT DEFAULT NULL,
  "features" TEXT DEFAULT NULL,
  "location_id" INTEGER DEFAULT NULL,
  "os" TEXT DEFAULT NULL,
  "status" INTEGER NOT NULL DEFAULT 0,
  "status_reason" TEXT NOT NULL,
  "ignore" INTEGER NOT NULL DEFAULT 0,
  "disabled" INTEGER NOT NULL DEFAULT 0,
  "uptime" INTEGER DEFAULT NULL,
  "agent_uptime" INTEGER NOT NULL DEFAULT 0,
  "last_polled" TEXT NULL DEFAULT NULL,
  "last_poll_attempted" TEXT NULL DEFAULT NULL,
  "last_polled_timetaken" REAL DEFAULT NULL,
  "last_discovered_timetaken" REAL DEFAULT NULL,
  "last_discovered" TEXT NULL DEFAULT NULL,
  "last_ping" TEXT NULL DEFAULT NULL,
  "last_ping_timetaken" REAL DEFAULT NULL,
  "purpose" TEXT DEFAULT NULL,
  "type" TEXT NOT NULL DEFAULT '',
  "serial" TEXT DEFAULT NULL,
  "icon" TEXT DEFAULT NULL,
  "poller_group" INTEGER NOT NULL DEFAULT 0,
  "override_sysLocation" INTEGER DEFAULT 0,
  "notes" TEXT DEFAULT NULL,
  "port_association_mode" INTEGER NOT NULL DEFAULT 1,
  "max_depth" INTEGER NOT NULL DEFAULT 0,
  "disable_notify" INTEGER NOT NULL DEFAULT 0,
  "ignore_status" INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS "ix_devices_sysname_index" ON "devices" ("sysName");
CREATE INDEX IF NOT EXISTS "ix_devices_os_index" ON "devices" ("os");
CREATE INDEX IF NOT EXISTS "ix_devices_status_index" ON "devices" ("status");
CREATE INDEX IF NOT EXISTS "ix_devices_last_polled_index" ON "devices" ("last_polled");
CREATE INDEX IF NOT EXISTS "ix_devices_last_poll_attempted_index" ON "devices" ("last_poll_attempted");
CREATE INDEX IF NOT EXISTS "ix_devices_hostname_sysname_display_index" ON "devices" ("hostname", "sysName", "display");

CREATE TABLE IF NOT EXISTS "devices_attribs" (
  "attrib_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "attrib_type" TEXT NOT NULL,
  "attrib_value" TEXT NOT NULL,
  "updated" TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS "ix_devices_attribs_device_id_index" ON "devices_attribs" ("device_id");

CREATE TABLE IF NOT EXISTS "device_groups" (
  "id" INTEGER PRIMARY KEY,
  "name" TEXT NOT NULL DEFAULT '',
  "desc" TEXT DEFAULT '',
  "type" TEXT NOT NULL DEFAULT 'dynamic',
  "rules" TEXT DEFAULT NULL,
  "pattern" TEXT DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_device_groups_name_unique" ON "device_groups" ("name");

CREATE TABLE IF NOT EXISTS "device_group_device" (
  "device_group_id" INTEGER NOT NULL,
  "device_id" INTEGER NOT NULL,
  PRIMARY KEY ("device_group_id", "device_id"),
  FOREIGN KEY ("device_group_id") REFERENCES "device_groups" ("id") ON DELETE CASCADE,
  FOREIGN KEY ("device_id") REFERENCES "devices" ("device_id") ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS "ix_device_group_device_device_group_id_index" ON "device_group_device" ("device_group_id");
CREATE INDEX IF NOT EXISTS "ix_device_group_device_device_id_index" ON "device_group_device" ("device_id");

CREATE TABLE IF NOT EXISTS "device_relationships" (
  "parent_device_id" INTEGER NOT NULL DEFAULT 0,
  "child_device_id" INTEGER NOT NULL,
  PRIMARY KEY ("parent_device_id", "child_device_id"),
  FOREIGN KEY ("child_device_id") REFERENCES "devices" ("device_id") ON DELETE CASCADE,
  FOREIGN KEY ("parent_device_id") REFERENCES "devices" ("device_id") ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS "ix_device_relationships_child_device_id_index" ON "device_relationships" ("child_device_id");

CREATE TABLE IF NOT EXISTS "device_outages" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "going_down" INTEGER NOT NULL,
  "up_again" INTEGER DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_device_outages_device_id_going_down_unique" ON "device_outages" ("device_id", "going_down");
CREATE INDEX IF NOT EXISTS "ix_device_outages_device_id_index" ON "device_outages" ("device_id");

CREATE TABLE IF NOT EXISTS "availability" (
  "availability_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "duration" INTEGER NOT NULL,
  "availability_perc" NUMERIC NOT NULL DEFAULT 0.000000
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_availability_device_id_duration_unique" ON "availability" ("device_id", "duration");
CREATE INDEX IF NOT EXISTS "ix_availability_device_id_index" ON "availability" ("device_id");

CREATE TABLE IF NOT EXISTS "entPhysical" (
  "entPhysical_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "entPhysicalIndex" INTEGER NOT NULL,
  "entPhysicalDescr" TEXT DEFAULT NULL,
  "entPhysicalClass" TEXT DEFAULT NULL,
  "entPhysicalName" TEXT DEFAULT NULL,
  "entPhysicalHardwareRev" TEXT DEFAULT NULL,
  "entPhysicalFirmwareRev" TEXT DEFAULT NULL,
  "entPhysicalSoftwareRev" TEXT DEFAULT NULL,
  "entPhysicalAlias" TEXT DEFAULT NULL,
  "entPhysicalAssetID" TEXT DEFAULT NULL,
  "entPhysicalIsFRU" TEXT DEFAULT NULL,
  "entPhysicalModelName" TEXT DEFAULT NULL,
  "entPhysicalVendorType" TEXT DEFAULT NULL,
  "entPhysicalSerialNum" TEXT DEFAULT NULL,
  "entPhysicalContainedIn" INTEGER NOT NULL DEFAULT 0,
  "entPhysicalParentRelPos" INTEGER NOT NULL DEFAULT -1,
  "entPhysicalMfgName" TEXT DEFAULT NULL,
  "ifIndex" INTEGER DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_entphysical_device_id_index" ON "entPhysical" ("device_id");

CREATE TABLE IF NOT EXISTS "transceivers" (
  "id" INTEGER PRIMARY KEY,
  "created_at" TEXT NULL DEFAULT NULL,
  "updated_at" TEXT NULL DEFAULT NULL,
  "device_id" INTEGER NOT NULL,
  "port_id" INTEGER NOT NULL,
  "index" TEXT NOT NULL,
  "entity_physical_index" INTEGER DEFAULT NULL,
  "type" TEXT DEFAULT NULL,
  "vendor" TEXT DEFAULT NULL,
  "oui" TEXT DEFAULT NULL,
  "model" TEXT DEFAULT NULL,
  "revision" TEXT DEFAULT NULL,
  "serial" TEXT DEFAULT NULL,
  "date" TEXT DEFAULT NULL,
  "ddm" INTEGER DEFAULT NULL,
  "encoding" TEXT DEFAULT NULL,
  "cable" TEXT DEFAULT NULL,
  "distance" INTEGER DEFAULT NULL,
  "wavelength" INTEGER DEFAULT NULL,
  "connector" TEXT DEFAULT NULL,
  "channels" INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS "ix_transceivers_device_id_entity_physical_index_index" ON "transceivers" ("device_id", "entity_physical_index");

CREATE TABLE IF NOT EXISTS "ports" (
  "port_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL DEFAULT 0,
  "port_descr_type" TEXT DEFAULT NULL,
  "port_descr_descr" TEXT DEFAULT NULL,
  "port_descr_circuit" TEXT DEFAULT NULL,
  "port_descr_speed" TEXT DEFAULT NULL,
  "port_descr_notes" TEXT DEFAULT NULL,
  "ifDescr" TEXT DEFAULT NULL,
  "ifName" TEXT DEFAULT NULL,
  "portName" TEXT DEFAULT NULL,
  "ifIndex" INTEGER DEFAULT 0,
  "ifSpeed" INTEGER DEFAULT NULL,
  "ifSpeed_prev" INTEGER DEFAULT NULL,
  "ifConnectorPresent" TEXT DEFAULT NULL,
  "ifOperStatus" TEXT DEFAULT NULL,
  "ifOperStatus_prev" TEXT DEFAULT NULL,
  "ifAdminStatus" TEXT DEFAULT NULL,
  "ifAdminStatus_prev" TEXT DEFAULT NULL,
  "ifDuplex" TEXT DEFAULT NULL,
  "ifMtu" INTEGER DEFAULT NULL,
  "ifType" TEXT DEFAULT NULL,
  "ifAlias" TEXT DEFAULT NULL,
  "ifPhysAddress" TEXT DEFAULT NULL,
  "ifLastChange" INTEGER NOT NULL DEFAULT 0,
  "ifVlan" TEXT DEFAULT NULL,
  "ifTrunk" TEXT DEFAULT NULL,
  "ifVrf" INTEGER NOT NULL DEFAULT 0,
  "ignore" INTEGER NOT NULL DEFAULT 0,
  "disabled" INTEGER NOT NULL DEFAULT 0,
  "deleted" INTEGER NOT NULL DEFAULT 0,
  "pagpOperationMode" TEXT DEFAULT NULL,
  "pagpPortState" TEXT DEFAULT NULL,
  "pagpPartnerDeviceId" TEXT DEFAULT NULL,
  "pagpPartnerLearnMethod" TEXT DEFAULT NULL,
  "pagpPartnerIfIndex" INTEGER DEFAULT NULL,
  "pagpPartnerGroupIfIndex" INTEGER DEFAULT NULL,
  "pagpPartnerDeviceName" TEXT DEFAULT NULL,
  "pagpEthcOperationMode" TEXT DEFAULT NULL,
  "pagpDeviceId" TEXT DEFAULT NULL,
  "pagpGroupIfIndex" INTEGER DEFAULT NULL,
  "ifInUcastPkts" INTEGER DEFAULT NULL,
  "ifInUcastPkts_prev" INTEGER DEFAULT NULL,
  "ifInUcastPkts_delta" INTEGER DEFAULT NULL,
  "ifInUcastPkts_rate" INTEGER DEFAULT NULL,
  "ifOutUcastPkts" INTEGER DEFAULT NULL,
  "ifOutUcastPkts_prev" INTEGER DEFAULT NULL,
  "ifOutUcastPkts_delta" INTEGER DEFAULT NULL,
  "ifOutUcastPkts_rate" INTEGER DEFAULT NULL,
  "ifInErrors" INTEGER DEFAULT NULL,
  "ifInErrors_prev" INTEGER DEFAULT NULL,
  "ifInErrors_delta" INTEGER DEFAULT NULL,
  "ifInErrors_rate" INTEGER DEFAULT NULL,
  "ifOutErrors" INTEGER DEFAULT NULL,
  "ifOutErrors_prev" INTEGER DEFAULT NULL,
  "ifOutErrors_delta" INTEGER DEFAULT NULL,
  "ifOutErrors_rate" INTEGER DEFAULT NULL,
  "ifInOctets" INTEGER DEFAULT NULL,
  "ifInOctets_prev" INTEGER DEFAULT NULL,
  "ifInOctets_delta" INTEGER DEFAULT NULL,
  "ifInOctets_rate" INTEGER DEFAULT NULL,
  "ifOutOctets" INTEGER DEFAULT NULL,
  "ifOutOctets_prev" INTEGER DEFAULT NULL,
  "ifOutOctets_delta" INTEGER DEFAULT NULL,
  "ifOutOctets_rate" INTEGER DEFAULT NULL,
  "poll_time" INTEGER DEFAULT NULL,
  "poll_prev" INTEGER DEFAULT NULL,
  "poll_period" INTEGER DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_ports_ifalias_port_descr_descr_portname_index" ON "ports" ("ifAlias", "port_descr_descr", "portName");
CREATE INDEX IF NOT EXISTS "ix_ports_ifdescr_ifname_index" ON "ports" ("ifDescr", "ifName");
CREATE INDEX IF NOT EXISTS "ix_ports_device_id_ifindex_index" ON "ports" ("device_id", "ifIndex");

CREATE TABLE IF NOT EXISTS "ports_statistics" (
  "port_id" INTEGER NOT NULL,
  "ifInNUcastPkts" INTEGER DEFAULT NULL,
  "ifInNUcastPkts_prev" INTEGER DEFAULT NULL,
  "ifInNUcastPkts_delta" INTEGER DEFAULT NULL,
  "ifInNUcastPkts_rate" INTEGER DEFAULT NULL,
  "ifOutNUcastPkts" INTEGER DEFAULT NULL,
  "ifOutNUcastPkts_prev" INTEGER DEFAULT NULL,
  "ifOutNUcastPkts_delta" INTEGER DEFAULT NULL,
  "ifOutNUcastPkts_rate" INTEGER DEFAULT NULL,
  "ifInDiscards" INTEGER DEFAULT NULL,
  "ifInDiscards_prev" INTEGER DEFAULT NULL,
  "ifInDiscards_delta" INTEGER DEFAULT NULL,
  "ifInDiscards_rate" INTEGER DEFAULT NULL,
  "ifOutDiscards" INTEGER DEFAULT NULL,
  "ifOutDiscards_prev" INTEGER DEFAULT NULL,
  "ifOutDiscards_delta" INTEGER DEFAULT NULL,
  "ifOutDiscards_rate" INTEGER DEFAULT NULL,
  "ifInUnknownProtos" INTEGER DEFAULT NULL,
  "ifInUnknownProtos_prev" INTEGER DEFAULT NULL,
  "ifInUnknownProtos_delta" INTEGER DEFAULT NULL,
  "ifInUnknownProtos_rate" INTEGER DEFAULT NULL,
  "ifInBroadcastPkts" INTEGER DEFAULT NULL,
  "ifInBroadcastPkts_prev" INTEGER DEFAULT NULL,
  "ifInBroadcastPkts_delta" INTEGER DEFAULT NULL,
  "ifInBroadcastPkts_rate" INTEGER DEFAULT NULL,
  "ifOutBroadcastPkts" INTEGER DEFAULT NULL,
  "ifOutBroadcastPkts_prev" INTEGER DEFAULT NULL,
  "ifOutBroadcastPkts_delta" INTEGER DEFAULT NULL,
  "ifOutBroadcastPkts_rate" INTEGER DEFAULT NULL,
  "ifInMulticastPkts" INTEGER DEFAULT NULL,
  "ifInMulticastPkts_prev" INTEGER DEFAULT NULL,
  "ifInMulticastPkts_delta" INTEGER DEFAULT NULL,
  "ifInMulticastPkts_rate" INTEGER DEFAULT NULL,
  "ifOutMulticastPkts" INTEGER DEFAULT NULL,
  "ifOutMulticastPkts_prev" INTEGER DEFAULT NULL,
  "ifOutMulticastPkts_delta" INTEGER DEFAULT NULL,
  "ifOutMulticastPkts_rate" INTEGER DEFAULT NULL,
  PRIMARY KEY ("port_id")
);

CREATE TABLE IF NOT EXISTS "ports_stack" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "high_ifIndex" INTEGER NOT NULL,
  "high_port_id" INTEGER DEFAULT NULL,
  "low_ifIndex" INTEGER NOT NULL,
  "low_port_id" INTEGER DEFAULT NULL,
  "ifStackStatus" TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_ports_stack_device_id_port_id_high_port_id_low_unique" ON "ports_stack" ("device_id", "high_ifIndex", "low_ifIndex");

CREATE TABLE IF NOT EXISTS "vlans" (
  "vlan_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER DEFAULT NULL,
  "vlan_vlan" INTEGER DEFAULT NULL,
  "vlan_domain" INTEGER DEFAULT NULL,
  "vlan_name" TEXT DEFAULT NULL,
  "vlan_type" TEXT DEFAULT NULL,
  "vlan_mtu" INTEGER DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_vlans_device_id" ON "vlans" ("device_id", "vlan_vlan");

CREATE TABLE IF NOT EXISTS "ports_vlans" (
  "port_vlan_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "port_id" INTEGER NOT NULL,
  "vlan" INTEGER NOT NULL,
  "baseport" INTEGER NOT NULL,
  "priority" INTEGER NOT NULL,
  "state" TEXT NOT NULL,
  "cost" INTEGER NOT NULL,
  "untagged" INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_ports_vlans_device_id_port_id_vlan_unique" ON "ports_vlans" ("device_id", "port_id", "vlan");
CREATE INDEX IF NOT EXISTS "ix_ports_vlans_port_id_index" ON "ports_vlans" ("port_id");

CREATE TABLE IF NOT EXISTS "ports_fdb" (
  "ports_fdb_id" INTEGER PRIMARY KEY,
  "port_id" INTEGER NOT NULL,
  "mac_address" TEXT NOT NULL,
  "vlan_id" INTEGER NOT NULL,
  "device_id" INTEGER NOT NULL,
  "created_at" TEXT NULL DEFAULT NULL,
  "updated_at" TEXT NULL DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_ports_fdb_port_id_index" ON "ports_fdb" ("port_id");
CREATE INDEX IF NOT EXISTS "ix_ports_fdb_mac_address_index" ON "ports_fdb" ("mac_address");
CREATE INDEX IF NOT EXISTS "ix_ports_fdb_vlan_id_index" ON "ports_fdb" ("vlan_id");
CREATE INDEX IF NOT EXISTS "ix_ports_fdb_device_id_index" ON "ports_fdb" ("device_id");

CREATE TABLE IF NOT EXISTS "links" (
  "id" INTEGER PRIMARY KEY,
  "local_port_id" INTEGER DEFAULT NULL,
  "local_device_id" INTEGER NOT NULL,
  "remote_port_id" INTEGER DEFAULT NULL,
  "active" INTEGER NOT NULL DEFAULT 1,
  "protocol" TEXT DEFAULT NULL,
  "remote_hostname" TEXT NOT NULL,
  "remote_device_id" INTEGER NOT NULL,
  "remote_port" TEXT NOT NULL,
  "remote_platform" TEXT DEFAULT NULL,
  "remote_version" TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS "ix_links_local_device_id" ON "links" ("local_device_id", "remote_device_id");
CREATE INDEX IF NOT EXISTS "ix_links_local_port_id_index" ON "links" ("local_port_id");
CREATE INDEX IF NOT EXISTS "ix_links_remote_port_id_index" ON "links" ("remote_port_id");

CREATE TABLE IF NOT EXISTS "vrfs" (
  "vrf_id" INTEGER PRIMARY KEY,
  "vrf_oid" TEXT NOT NULL,
  "vrf_name" TEXT DEFAULT NULL,
  "bgpLocalAs" INTEGER DEFAULT NULL,
  "mplsVpnVrfRouteDistinguisher" TEXT DEFAULT NULL,
  "mplsVpnVrfDescription" TEXT NOT NULL,
  "device_id" INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS "ix_vrfs_device_id_index" ON "vrfs" ("device_id");

CREATE TABLE IF NOT EXISTS "ipv4_networks" (
  "ipv4_network_id" INTEGER PRIMARY KEY,
  "ipv4_network" TEXT NOT NULL,
  "context_name" TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS "ipv4_addresses" (
  "ipv4_address_id" INTEGER PRIMARY KEY,
  "ipv4_address" TEXT NOT NULL,
  "ipv4_prefixlen" INTEGER NOT NULL,
  "ipv4_network_id" INTEGER NOT NULL DEFAULT 0,
  "port_id" INTEGER NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_ipv4_addresses_port_id_index" ON "ipv4_addresses" ("port_id");

CREATE TABLE IF NOT EXISTS "ipv6_networks" (
  "ipv6_network_id" INTEGER PRIMARY KEY,
  "ipv6_network" TEXT NOT NULL,
  "context_name" TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS "ipv6_addresses" (
  "ipv6_address_id" INTEGER PRIMARY KEY,
  "ipv6_address" TEXT NOT NULL,
  "ipv6_compressed" TEXT NOT NULL,
  "ipv6_prefixlen" INTEGER NOT NULL,
  "ipv6_origin" TEXT NOT NULL,
  "ipv6_network_id" INTEGER NOT NULL DEFAULT 0,
  "port_id" INTEGER NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_ipv6_addresses_port_id_index" ON "ipv6_addresses" ("port_id");

CREATE TABLE IF NOT EXISTS "ipv4_mac" (
  "id" INTEGER PRIMARY KEY,
  "port_id" INTEGER NOT NULL,
  "device_id" INTEGER DEFAULT NULL,
  "mac_address" TEXT NOT NULL,
  "ipv4_address" TEXT NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_ipv4_mac_port_id_index" ON "ipv4_mac" ("port_id");
CREATE INDEX IF NOT EXISTS "ix_ipv4_mac_mac_address_index" ON "ipv4_mac" ("mac_address");
CREATE INDEX IF NOT EXISTS "ix_ipv4_mac_device_id_index" ON "ipv4_mac" ("device_id");

CREATE TABLE IF NOT EXISTS "ipv6_nd" (
  "id" INTEGER PRIMARY KEY,
  "created_at" TEXT NULL DEFAULT NULL,
  "updated_at" TEXT NULL DEFAULT NULL,
  "port_id" INTEGER NOT NULL,
  "device_id" INTEGER NOT NULL,
  "mac_address" TEXT NOT NULL,
  "ipv6_address" TEXT NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_ipv6_nd_port_id_index" ON "ipv6_nd" ("port_id");
CREATE INDEX IF NOT EXISTS "ix_ipv6_nd_device_id_index" ON "ipv6_nd" ("device_id");

CREATE TABLE IF NOT EXISTS "route" (
  "route_id" INTEGER PRIMARY KEY,
  "created_at" TEXT NULL DEFAULT NULL,
  "updated_at" TEXT NULL DEFAULT NULL,
  "device_id" INTEGER NOT NULL,
  "port_id" INTEGER NOT NULL,
  "context_name" TEXT DEFAULT NULL,
  "inetCidrRouteIfIndex" INTEGER NOT NULL,
  "inetCidrRouteType" INTEGER NOT NULL,
  "inetCidrRouteProto" INTEGER NOT NULL,
  "inetCidrRouteNextHopAS" INTEGER NOT NULL,
  "inetCidrRouteMetric1" INTEGER NOT NULL,
  "inetCidrRouteDestType" TEXT NOT NULL,
  "inetCidrRouteDest" TEXT NOT NULL,
  "inetCidrRouteNextHopType" TEXT NOT NULL,
  "inetCidrRouteNextHop" TEXT NOT NULL,
  "inetCidrRoutePolicy" TEXT NOT NULL,
  "inetCidrRoutePfxLen" INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS "sensors" (
  "sensor_id" INTEGER PRIMARY KEY,
  "sensor_deleted" INTEGER NOT NULL DEFAULT 0,
  "sensor_class" TEXT NOT NULL,
  "device_id" INTEGER NOT NULL DEFAULT 0,
  "poller_type" TEXT NOT NULL DEFAULT 'snmp',
  "sensor_oid" TEXT NOT NULL,
  "sensor_index" TEXT DEFAULT NULL,
  "sensor_type" TEXT NOT NULL,
  "sensor_descr" TEXT DEFAULT NULL,
  "group" TEXT DEFAULT NULL,
  "sensor_divisor" INTEGER NOT NULL DEFAULT 1,
  "sensor_multiplier" INTEGER NOT NULL DEFAULT 1,
  "sensor_current" REAL DEFAULT NULL,
  "sensor_limit" REAL DEFAULT NULL,
  "sensor_limit_warn" REAL DEFAULT NULL,
  "sensor_limit_low" REAL DEFAULT NULL,
  "sensor_limit_low_warn" REAL DEFAULT NULL,
  "sensor_alert" INTEGER NOT NULL DEFAULT 1,
  "sensor_custom" TEXT NOT NULL DEFAULT 'No' CHECK ("sensor_custom" IN ('No','Yes')),
  "entPhysicalIndex" TEXT DEFAULT NULL,
  "entPhysicalIndex_measured" TEXT DEFAULT NULL,
  "lastupdate" TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "sensor_prev" REAL DEFAULT NULL,
  "user_func" TEXT DEFAULT NULL,
  "rrd_type" TEXT NOT NULL DEFAULT 'GAUGE' CHECK ("rrd_type" IN ('GAUGE','COUNTER','DERIVE','DCOUNTER','DDERIVE','ABSOLUTE')),
  FOREIGN KEY ("device_id") REFERENCES "devices" ("device_id") ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS "ix_sensors_sensor_class_index" ON "sensors" ("sensor_class");
CREATE INDEX IF NOT EXISTS "ix_sensors_device_id_index" ON "sensors" ("device_id");
CREATE INDEX IF NOT EXISTS "ix_sensors_sensor_type_index" ON "sensors" ("sensor_type");

CREATE TABLE IF NOT EXISTS "state_indexes" (
  "state_index_id" INTEGER PRIMARY KEY,
  "state_name" TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_state_indexes_state_name_unique" ON "state_indexes" ("state_name");

CREATE TABLE IF NOT EXISTS "state_translations" (
  "state_translation_id" INTEGER PRIMARY KEY,
  "state_index_id" INTEGER NOT NULL,
  "state_descr" TEXT NOT NULL,
  "state_draw_graph" INTEGER NOT NULL,
  "state_value" INTEGER NOT NULL DEFAULT 0,
  "state_generic_value" INTEGER NOT NULL,
  "state_lastupdated" TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_state_translations_state_index_id_state_value_unique" ON "state_translations" ("state_index_id", "state_value");

CREATE TABLE IF NOT EXISTS "sensors_to_state_indexes" (
  "sensors_to_state_translations_id" INTEGER PRIMARY KEY,
  "sensor_id" INTEGER NOT NULL,
  "state_index_id" INTEGER NOT NULL,
  FOREIGN KEY ("state_index_id") REFERENCES "state_indexes" ("state_index_id"),
  FOREIGN KEY ("sensor_id") REFERENCES "sensors" ("sensor_id") ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_sensors_to_state_indexes_sensor_id_state_index_id_unique" ON "sensors_to_state_indexes" ("sensor_id", "state_index_id");
CREATE INDEX IF NOT EXISTS "ix_sensors_to_state_indexes_state_index_id_index" ON "sensors_to_state_indexes" ("state_index_id");

CREATE TABLE IF NOT EXISTS "processors" (
  "processor_id" INTEGER PRIMARY KEY,
  "entPhysicalIndex" INTEGER NOT NULL DEFAULT 0,
  "hrDeviceIndex" INTEGER DEFAULT NULL,
  "device_id" INTEGER NOT NULL,
  "processor_oid" TEXT NOT NULL,
  "processor_index" TEXT NOT NULL,
  "processor_type" TEXT NOT NULL,
  "processor_usage" INTEGER NOT NULL,
  "processor_descr" TEXT NOT NULL,
  "processor_precision" INTEGER NOT NULL DEFAULT 1,
  "processor_perc_warn" INTEGER DEFAULT 75
);
CREATE INDEX IF NOT EXISTS "ix_processors_device_id_index" ON "processors" ("device_id");

CREATE TABLE IF NOT EXISTS "mempools" (
  "mempool_id" INTEGER PRIMARY KEY,
  "mempool_index" TEXT NOT NULL,
  "entPhysicalIndex" INTEGER DEFAULT NULL,
  "mempool_type" TEXT NOT NULL,
  "mempool_class" TEXT NOT NULL DEFAULT 'system',
  "mempool_precision" INTEGER NOT NULL DEFAULT 1,
  "mempool_descr" TEXT NOT NULL,
  "device_id" INTEGER NOT NULL,
  "mempool_perc" INTEGER NOT NULL,
  "mempool_perc_oid" TEXT DEFAULT NULL,
  "mempool_used" INTEGER NOT NULL,
  "mempool_used_oid" TEXT DEFAULT NULL,
  "mempool_free" INTEGER NOT NULL,
  "mempool_free_oid" TEXT DEFAULT NULL,
  "mempool_total" INTEGER NOT NULL,
  "mempool_total_oid" TEXT DEFAULT NULL,
  "mempool_largestfree" INTEGER DEFAULT NULL,
  "mempool_lowestfree" INTEGER DEFAULT NULL,
  "mempool_deleted" INTEGER NOT NULL DEFAULT 0,
  "mempool_perc_warn" INTEGER DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_mempools_device_id_index" ON "mempools" ("device_id");

CREATE TABLE IF NOT EXISTS "storage" (
  "storage_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "type" TEXT NOT NULL,
  "storage_index" TEXT DEFAULT NULL,
  "storage_type" TEXT DEFAULT NULL,
  "storage_descr" TEXT NOT NULL,
  "storage_size" INTEGER NOT NULL,
  "storage_size_oid" TEXT DEFAULT NULL,
  "storage_units" INTEGER NOT NULL,
  "storage_used" INTEGER NOT NULL DEFAULT 0,
  "storage_used_oid" TEXT DEFAULT NULL,
  "storage_free" INTEGER NOT NULL DEFAULT 0,
  "storage_free_oid" TEXT DEFAULT NULL,
  "storage_perc" INTEGER NOT NULL DEFAULT 0,
  "storage_perc_oid" TEXT DEFAULT NULL,
  "storage_perc_warn" INTEGER DEFAULT 60
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_storage_device_id_storage_mib_storage_index_unique" ON "storage" ("device_id", "type", "storage_index");
CREATE INDEX IF NOT EXISTS "ix_storage_device_id_index" ON "storage" ("device_id");

CREATE TABLE IF NOT EXISTS "bgpPeers" (
  "bgpPeer_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "vrf_id" INTEGER DEFAULT NULL,
  "astext" TEXT NOT NULL,
  "bgpPeerIdentifier" TEXT NOT NULL,
  "bgpPeerRemoteAs" INTEGER NOT NULL,
  "bgpPeerState" TEXT NOT NULL,
  "bgpPeerAdminStatus" TEXT NOT NULL,
  "bgpPeerLastErrorCode" INTEGER DEFAULT NULL,
  "bgpPeerLastErrorSubCode" INTEGER DEFAULT NULL,
  "bgpPeerLastErrorText" TEXT DEFAULT NULL,
  "bgpPeerIface" INTEGER DEFAULT NULL,
  "bgpLocalAddr" TEXT NOT NULL,
  "bgpPeerRemoteAddr" TEXT NOT NULL,
  "bgpPeerDescr" TEXT NOT NULL DEFAULT '',
  "bgpPeerInUpdates" INTEGER NOT NULL,
  "bgpPeerOutUpdates" INTEGER NOT NULL,
  "bgpPeerInTotalMessages" INTEGER NOT NULL,
  "bgpPeerOutTotalMessages" INTEGER NOT NULL,
  "bgpPeerFsmEstablishedTime" INTEGER NOT NULL,
  "bgpPeerInUpdateElapsedTime" INTEGER NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE INDEX IF NOT EXISTS "ix_bgppeers_device_id_context_name_index" ON "bgpPeers" ("device_id", "context_name");

CREATE TABLE IF NOT EXISTS "bgpPeers_cbgp" (
  "device_id" INTEGER NOT NULL,
  "bgpPeerIdentifier" TEXT NOT NULL,
  "afi" TEXT NOT NULL,
  "safi" TEXT NOT NULL,
  "AcceptedPrefixes" INTEGER NOT NULL,
  "DeniedPrefixes" INTEGER NOT NULL,
  "PrefixAdminLimit" INTEGER NOT NULL,
  "PrefixThreshold" INTEGER NOT NULL,
  "PrefixClearThreshold" INTEGER NOT NULL,
  "AdvertisedPrefixes" INTEGER NOT NULL,
  "SuppressedPrefixes" INTEGER NOT NULL,
  "WithdrawnPrefixes" INTEGER NOT NULL,
  "AcceptedPrefixes_delta" INTEGER NOT NULL,
  "AcceptedPrefixes_prev" INTEGER NOT NULL,
  "DeniedPrefixes_delta" INTEGER NOT NULL,
  "DeniedPrefixes_prev" INTEGER NOT NULL,
  "AdvertisedPrefixes_delta" INTEGER NOT NULL,
  "AdvertisedPrefixes_prev" INTEGER NOT NULL,
  "SuppressedPrefixes_delta" INTEGER NOT NULL,
  "SuppressedPrefixes_prev" INTEGER NOT NULL,
  "WithdrawnPrefixes_delta" INTEGER NOT NULL,
  "WithdrawnPrefixes_prev" INTEGER NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_bgppeers_cbgp_device_id_bgppeeridentifier_afi_safi_unique" ON "bgpPeers_cbgp" ("device_id", "bgpPeerIdentifier", "afi", "safi");
CREATE INDEX IF NOT EXISTS "ix_bgppeers_cbgp_device_id_bgppeeridentifier_context_name_index" ON "bgpPeers_cbgp" ("device_id", "bgpPeerIdentifier", "context_name");

CREATE TABLE IF NOT EXISTS "ospf_instances" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "ospf_instance_id" INTEGER NOT NULL,
  "ospfRouterId" TEXT NOT NULL,
  "ospfAdminStat" TEXT NOT NULL,
  "ospfVersionNumber" TEXT NOT NULL,
  "ospfAreaBdrRtrStatus" TEXT NOT NULL,
  "ospfASBdrRtrStatus" TEXT NOT NULL,
  "ospfExternLsaCount" INTEGER NOT NULL,
  "ospfExternLsaCksumSum" INTEGER NOT NULL,
  "ospfTOSSupport" TEXT NOT NULL,
  "ospfOriginateNewLsas" INTEGER NOT NULL,
  "ospfRxNewLsas" INTEGER NOT NULL,
  "ospfExtLsdbLimit" INTEGER DEFAULT NULL,
  "ospfMulticastExtensions" INTEGER DEFAULT NULL,
  "ospfExitOverflowInterval" INTEGER DEFAULT NULL,
  "ospfDemandExtensions" TEXT DEFAULT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_ospf_instances_device_id_ospf_instance_id_context_name_unique" ON "ospf_instances" ("device_id", "ospf_instance_id", "context_name");

CREATE TABLE IF NOT EXISTS "ospf_areas" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "ospfAreaId" TEXT NOT NULL,
  "ospfAuthType" TEXT DEFAULT NULL,
  "ospfImportAsExtern" TEXT NOT NULL,
  "ospfSpfRuns" INTEGER NOT NULL,
  "ospfAreaBdrRtrCount" INTEGER NOT NULL,
  "ospfAsBdrRtrCount" INTEGER NOT NULL,
  "ospfAreaLsaCount" INTEGER NOT NULL,
  "ospfAreaLsaCksumSum" INTEGER NOT NULL,
  "ospfAreaSummary" TEXT NOT NULL,
  "ospfAreaStatus" TEXT NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_ospf_areas_device_id_ospfareaid_context_name_unique" ON "ospf_areas" ("device_id", "ospfAreaId", "context_name");

CREATE TABLE IF NOT EXISTS "ospf_ports" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "port_id" INTEGER NOT NULL,
  "ospf_port_id" TEXT NOT NULL,
  "ospfIfIpAddress" TEXT NOT NULL,
  "ospfAddressLessIf" INTEGER NOT NULL,
  "ospfIfAreaId" TEXT NOT NULL,
  "ospfIfType" TEXT DEFAULT NULL,
  "ospfIfAdminStat" TEXT DEFAULT NULL,
  "ospfIfRtrPriority" INTEGER DEFAULT NULL,
  "ospfIfTransitDelay" INTEGER DEFAULT NULL,
  "ospfIfRetransInterval" INTEGER DEFAULT NULL,
  "ospfIfHelloInterval" INTEGER DEFAULT NULL,
  "ospfIfRtrDeadInterval" INTEGER DEFAULT NULL,
  "ospfIfPollInterval" INTEGER DEFAULT NULL,
  "ospfIfState" TEXT DEFAULT NULL,
  "ospfIfDesignatedRouter" TEXT DEFAULT NULL,
  "ospfIfBackupDesignatedRouter" TEXT DEFAULT NULL,
  "ospfIfEvents" INTEGER DEFAULT NULL,
  "ospfIfAuthKey" TEXT DEFAULT NULL,
  "ospfIfStatus" TEXT DEFAULT NULL,
  "ospfIfMulticastForwarding" TEXT DEFAULT NULL,
  "ospfIfDemand" TEXT DEFAULT NULL,
  "ospfIfAuthType" TEXT DEFAULT NULL,
  "ospfIfMetricIpAddress" TEXT DEFAULT NULL,
  "ospfIfMetricAddressLessIf" INTEGER DEFAULT NULL,
  "ospfIfMetricTOS" INTEGER DEFAULT NULL,
  "ospfIfMetricValue" INTEGER DEFAULT NULL,
  "ospfIfMetricStatus" TEXT DEFAULT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_ospf_ports_device_id_ospf_port_id_context_name_unique" ON "ospf_ports" ("device_id", "ospf_port_id", "context_name");

CREATE TABLE IF NOT EXISTS "ospf_nbrs" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "port_id" INTEGER DEFAULT NULL,
  "ospf_nbr_id" TEXT NOT NULL,
  "ospfNbrIpAddr" TEXT NOT NULL,
  "ospfNbrAddressLessIndex" INTEGER NOT NULL,
  "ospfNbrRtrId" TEXT NOT NULL,
  "ospfNbrOptions" INTEGER NOT NULL,
  "ospfNbrPriority" INTEGER NOT NULL,
  "ospfNbrState" TEXT NOT NULL,
  "ospfNbrEvents" INTEGER NOT NULL,
  "ospfNbrLsRetransQLen" INTEGER NOT NULL,
  "ospfNbmaNbrStatus" TEXT NOT NULL,
  "ospfNbmaNbrPermanence" TEXT NOT NULL,
  "ospfNbrHelloSuppressed" TEXT NOT NULL,
  "context_name" TEXT DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_ospf_nbrs_device_id_ospf_nbr_id_context_name_unique" ON "ospf_nbrs" ("device_id", "ospf_nbr_id", "context_name");

CREATE TABLE IF NOT EXISTS "isis_adjacencies" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "index" TEXT DEFAULT NULL,
  "port_id" INTEGER DEFAULT NULL,
  "ifIndex" INTEGER NOT NULL,
  "isisISAdjState" TEXT NOT NULL,
  "isisISAdjNeighSysType" TEXT DEFAULT NULL,
  "isisISAdjNeighSysID" TEXT DEFAULT NULL,
  "isisISAdjNeighPriority" TEXT DEFAULT NULL,
  "isisISAdjLastUpTime" INTEGER DEFAULT NULL,
  "isisISAdjAreaAddress" TEXT DEFAULT NULL,
  "isisISAdjIPAddrType" TEXT DEFAULT NULL,
  "isisISAdjIPAddrAddress" TEXT DEFAULT NULL,
  "isisCircAdminState" TEXT NOT NULL DEFAULT 'off'
);
CREATE INDEX IF NOT EXISTS "ix_isis_adjacencies_device_id_index" ON "isis_adjacencies" ("device_id");
CREATE INDEX IF NOT EXISTS "ix_isis_adjacencies_port_id_index" ON "isis_adjacencies" ("port_id");
CREATE INDEX IF NOT EXISTS "ix_isis_adjacencies_ifindex_index" ON "isis_adjacencies" ("ifIndex");

CREATE TABLE IF NOT EXISTS "eventlog" (
  "event_id" INTEGER PRIMARY KEY,
  "device_id" INTEGER DEFAULT NULL,
  "datetime" TEXT NOT NULL DEFAULT '1970-01-02 00:00:01',
  "message" TEXT DEFAULT NULL,
  "type" TEXT DEFAULT NULL,
  "reference" TEXT DEFAULT NULL,
  "username" TEXT DEFAULT NULL,
  "severity" INTEGER NOT NULL DEFAULT 2
);
CREATE INDEX IF NOT EXISTS "ix_eventlog_device_id_index" ON "eventlog" ("device_id");
CREATE INDEX IF NOT EXISTS "ix_eventlog_datetime_index" ON "eventlog" ("datetime");

CREATE TABLE IF NOT EXISTS "alert_rules" (
  "id" INTEGER PRIMARY KEY,
  "rule" TEXT NOT NULL,
  "severity" TEXT NOT NULL CHECK ("severity" IN ('ok','warning','critical')),
  "extra" TEXT NOT NULL,
  "disabled" INTEGER NOT NULL,
  "name" TEXT NOT NULL,
  "query" TEXT NOT NULL,
  "builder" TEXT NOT NULL,
  "proc" TEXT DEFAULT NULL,
  "invert_map" INTEGER NOT NULL DEFAULT 0,
  "notes" TEXT DEFAULT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_alert_rules_name_unique" ON "alert_rules" ("name");

CREATE TABLE IF NOT EXISTS "alerts" (
  "id" INTEGER PRIMARY KEY,
  "device_id" INTEGER NOT NULL,
  "rule_id" INTEGER NOT NULL,
  "state" INTEGER NOT NULL,
  "alerted" INTEGER NOT NULL,
  "open" INTEGER NOT NULL,
  "note" TEXT DEFAULT NULL,
  "timestamp" TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "info" TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_alerts_device_id_rule_id_unique" ON "alerts" ("device_id", "rule_id");
CREATE INDEX IF NOT EXISTS "ix_alerts_device_id_index" ON "alerts" ("device_id");
CREATE INDEX IF NOT EXISTS "ix_alerts_rule_id_index" ON "alerts" ("rule_id");

CREATE TABLE IF NOT EXISTS "alert_log" (
  "id" INTEGER PRIMARY KEY,
  "rule_id" INTEGER NOT NULL,
  "device_id" INTEGER NOT NULL,
  "state" INTEGER NOT NULL,
  "details" BLOB DEFAULT NULL,
  "time_logged" TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS "ix_alert_log_time_logged_index" ON "alert_log" ("time_logged");
CREATE INDEX IF NOT EXISTS "ix_alert_log_rule_id_device_id_state_index" ON "alert_log" ("rule_id", "device_id", "state");
CREATE INDEX IF NOT EXISTS "ix_alert_log_device_id_rule_id_time_logged_index" ON "alert_log" ("device_id", "rule_id", "time_logged");

CREATE TABLE IF NOT EXISTS "alert_templates" (
  "id" INTEGER PRIMARY KEY,
  "name" TEXT NOT NULL,
  "template" TEXT NOT NULL,
  "title" TEXT DEFAULT NULL,
  "title_rec" TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS "alert_template_map" (
  "id" INTEGER PRIMARY KEY,
  "alert_templates_id" INTEGER NOT NULL,
  "alert_rule_id" INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS "ix_alert_template_map_alert_templates_id" ON "alert_template_map" ("alert_templates_id", "alert_rule_id");

CREATE TABLE IF NOT EXISTS "alert_transports" (
  "transport_id" INTEGER PRIMARY KEY,
  "transport_name" TEXT NOT NULL,
  "transport_type" TEXT NOT NULL DEFAULT 'mail',
  "is_default" INTEGER NOT NULL DEFAULT 0,
  "transport_config" TEXT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS "alert_transport_map" (
  "id" INTEGER PRIMARY KEY,
  "rule_id" INTEGER NOT NULL,
  "transport_or_group_id" INTEGER NOT NULL,
  "target_type" TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS "alert_device_map" (
  "id" INTEGER PRIMARY KEY,
  "rule_id" INTEGER NOT NULL,
  "device_id" INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_alert_device_map_rule_id_device_id_unique" ON "alert_device_map" ("rule_id", "device_id");

CREATE TABLE IF NOT EXISTS "alert_group_map" (
  "id" INTEGER PRIMARY KEY,
  "rule_id" INTEGER NOT NULL,
  "group_id" INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_alert_group_map_rule_id_group_id_unique" ON "alert_group_map" ("rule_id", "group_id");

CREATE TABLE IF NOT EXISTS "alert_location_map" (
  "id" INTEGER PRIMARY KEY,
  "rule_id" INTEGER NOT NULL,
  "location_id" INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_alert_location_map_rule_id_location_id_uindex" ON "alert_location_map" ("rule_id", "location_id");

CREATE TABLE IF NOT EXISTS "alert_schedule" (
  "schedule_id" INTEGER PRIMARY KEY,
  "recurring" INTEGER NOT NULL DEFAULT 0,
  "start" TEXT NOT NULL DEFAULT '1970-01-02 00:00:01',
  "end" TEXT NOT NULL DEFAULT '1970-01-02 00:00:01',
  "recurring_day" TEXT DEFAULT NULL,
  "title" TEXT NOT NULL,
  "notes" TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS "alert_schedulables" (
  "item_id" INTEGER PRIMARY KEY,
  "schedule_id" INTEGER NOT NULL,
  "alert_schedulable_id" INTEGER NOT NULL,
  "alert_schedulable_type" TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS "ix_alert_schedulables_schedulable_morph_index" ON "alert_schedulables" ("alert_schedulable_type", "alert_schedulable_id");
CREATE INDEX IF NOT EXISTS "ix_alert_schedulables_schedule_id_index" ON "alert_schedulables" ("schedule_id");

CREATE TABLE IF NOT EXISTS "pdb_ix" (
  "pdb_ix_id" INTEGER PRIMARY KEY,
  "ix_id" INTEGER NOT NULL,
  "name" TEXT NOT NULL,
  "asn" INTEGER NOT NULL,
  "timestamp" INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS "pdb_ix_peers" (
  "pdb_ix_peers_id" INTEGER PRIMARY KEY,
  "ix_id" INTEGER NOT NULL,
  "peer_id" INTEGER NOT NULL,
  "remote_asn" INTEGER NOT NULL,
  "remote_ipaddr4" TEXT DEFAULT NULL,
  "remote_ipaddr6" TEXT DEFAULT NULL,
  "name" TEXT DEFAULT NULL,
  "timestamp" INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS "vendor_ouis" (
  "id" INTEGER PRIMARY KEY,
  "vendor" TEXT NOT NULL,
  "oui" TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS "ix_vendor_ouis_oui_unique" ON "vendor_ouis" ("oui");
