#!/usr/bin/env python3
"""
lapsemon.discover - per-device discovery, module by module.

Each module returns the rows it would store, keyed by table, in the shape of
LibreNMS's module dump (tests/data/<fixture>.json, 'discovery' section), so
tools/golden_discover.py can compare them directly. Writing to state.db comes
with the YAML engine.

    from lapsemon.discover import discover
    result = discover(probe, store)        # {'os': {'devices': [{...}]}}
    result.os_name                         # detected OS

Modules not in IMPLEMENTED are not run. Implemented so far:

    os    Core::discover (sysObjectID, sysName, sysDescr, OS detection, type)
          and the generic half of the Os module (sysContact, sysLocation).
          hardware, version, features, serial and icon come from the YAML
          'os' section and land with the YAML engine; until then they are None.
    sensors  the yaml and entity-sensor sources (lapsemon.sensors,
          lapsemon.entity_sensor); legacy and per-OS PHP sources are not ported.
"""

from __future__ import annotations

from typing import Callable, Optional

from .defs import DefinitionStore
from .sensors import discover_sensors, dump_rows

__all__ = ["SCORED_MODULES", "IMPLEMENTED", "Discovered", "discover", "discover_os"]

# Modules golden_discover scores, in the order the roadmap implements them.
SCORED_MODULES = ("os", "sensors", "processors", "mempools", "storage")

SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
SYS_CONTACT = "1.3.6.1.2.1.1.4.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"
SYS_LOCATION = "1.3.6.1.2.1.1.6.0"


class Discovered(dict):
    """{module: {table: [rows]}}, plus the OS detection chose."""

    os_name: str = ""


def _core(probe, store: DefinitionStore) -> dict:
    """Core::discover: numeric get of the three system OIDs, then detection."""
    vbs = probe.get_items([SYS_OBJECT_ID, SYS_DESCR, SYS_NAME])
    oid, descr, name = (probe.format(vb, options="-On") for vb in vbs)
    os_name = store.detect(descr or "", oid or "", probe=probe)
    od = store.os.get(os_name)
    if name is not None:
        # Device::setSysNameAttribute
        name = name.strip().lower().replace("\n", "")
    return {"sysObjectID": oid, "sysName": name, "sysDescr": descr,
            "os": os_name, "type": od.type if od else None}


def _sys_contact(probe) -> Optional[str]:
    # Os::sysContact: str_replace(['', '"', '\n', 'not set'], '') - '\n' is literal in PHP single quotes
    v = probe.get(SYS_CONTACT)
    if v is None:
        return None
    for s in ('"', "\\n", "not set"):
        v = v.replace(s, "")
    return v or None


def discover_os(probe, store: DefinitionStore, core: dict) -> dict:
    """Rows for the 'os' module dump: one devices row, columns as Os::dump selects them."""
    location = probe.get(SYS_LOCATION)
    row = {
        "sysName": core["sysName"],
        "sysObjectID": core["sysObjectID"],
        "sysDescr": core["sysDescr"],
        "sysContact": _sys_contact(probe),
        "version": None,
        "hardware": None,
        "features": None,
        "location": location if location else None,
        "os": core["os"],
        "type": core["type"],
        "serial": None,
        "icon": None,
    }
    return {"devices": [row]}


def discover_sensors_module(probe, store: DefinitionStore, core: dict) -> Optional[dict]:
    """Sources yaml and entity-sensor; other PHP sources are not ported."""
    ports = core.get("ports")
    if ports is None and core.get("port_lookup"):
        from .entity_sensor import port_names
        ports = lambda: port_names(probe)  # noqa: E731
    sensors, translations = discover_sensors(probe, store, core["os"], core, ports=ports)
    return dump_rows(sensors, translations)


IMPLEMENTED: dict = {
    "os": discover_os,
    "sensors": discover_sensors_module,
}


def discover(probe, store: DefinitionStore, modules: Optional[list] = None,
             port_lookup: bool = True, ports: Optional[dict] = None) -> Discovered:
    """Run Core, then each implemented module asked for (default: all implemented).

    Some modules match interfaces by ifName, as LibreNMS does from the ports the
    ports module stored. ports ({ifName: ifIndex}) supplies them; otherwise
    port_lookup walks IF-MIB::ifName when first needed, or, when False, there are none.
    golden_discover passes the ports in the fixture's own test data.
    """
    core = _core(probe, store)
    core["port_lookup"] = port_lookup
    core["ports"] = ports
    if probe.symbols is not None:
        od = store.os.get(core["os"])
        if od is not None:
            # LibreNMS adds the OS's MIB directories to the search path once the OS is known
            probe.groups = probe.symbols.groups_for_os(od)
    out = Discovered()
    out.os_name = core["os"]
    for module in modules or list(IMPLEMENTED):
        fn: Optional[Callable] = IMPLEMENTED.get(module)
        if fn is not None:
            out[module] = fn(probe, store, core)
    return out
