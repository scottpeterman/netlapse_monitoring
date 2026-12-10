#!/usr/bin/env python3
"""
lapsemon.transport - SnmpTransport over the network, with pysnmp (pure Python).

    from lapsemon.transport import PysnmpTransport, SnmpCredentials
    creds = SnmpCredentials.v2c("public")
    creds = SnmpCredentials.v3("monitor", auth_protocol="sha256", auth_key="...",
                               priv_protocol="aes", priv_key="...")
    with PysnmpTransport("192.0.2.10", creds) as t:
        t.get_items(["1.3.6.1.2.1.1.1.0"])
        t.walk_items("1.3.6.1.2.1.2.2.1.2")

Walks use GETBULK (v2c, v3) or GETNEXT (v1), stay inside the requested
subtree, and stop on a non-increasing OID, as net-snmp's snmpbulkwalk does.
A context is sent as the v3 contextName, or for v1/v2c as 'community@context'
(Cisco's per-VLAN convention, as LibreNMS builds it).

Timeouts and authentication failures raise SnmpConnectionError, so callers can
tell 'the device did not answer' from 'the table is empty'.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Optional, Sequence

from .snmp import (COUNTER32, COUNTER64, END_OF_MIB_VIEW, GAUGE32, INTEGER, IP_ADDRESS,
                   NO_SUCH_INSTANCE, NO_SUCH_OBJECT, NULL, OBJECT_IDENTIFIER, OCTET_STRING,
                   OPAQUE, TIMETICKS, Varbind, oid_key)

__all__ = ["SnmpCredentials", "PysnmpTransport", "SnmpConnectionError"]


class SnmpConnectionError(Exception):
    """The agent did not answer, or rejected the credentials."""


_AUTH = {"md5": "usmHMACMD5AuthProtocol", "sha": "usmHMACSHAAuthProtocol",
         "sha224": "usmHMAC128SHA224AuthProtocol", "sha256": "usmHMAC192SHA256AuthProtocol",
         "sha384": "usmHMAC256SHA384AuthProtocol", "sha512": "usmHMAC384SHA512AuthProtocol"}
_PRIV = {"des": "usmDESPrivProtocol", "3des": "usm3DESEDEPrivProtocol",
         "aes": "usmAesCfb128Protocol", "aes128": "usmAesCfb128Protocol",
         "aes192": "usmAesCfb192Protocol", "aes256": "usmAesCfb256Protocol",
         "aes192c": "usmAesBlumenthalCfb192Protocol", "aes256c": "usmAesBlumenthalCfb256Protocol"}


@dataclass
class SnmpCredentials:
    version: str = "v2c"                    # v1 | v2c | v3
    community: str = ""
    username: str = ""
    auth_protocol: Optional[str] = None     # md5 sha sha224 sha256 sha384 sha512
    auth_key: Optional[str] = None
    priv_protocol: Optional[str] = None     # des 3des aes aes192 aes256 aes192c aes256c
    priv_key: Optional[str] = None

    @classmethod
    def v2c(cls, community: str) -> "SnmpCredentials":
        return cls("v2c", community=community)

    @classmethod
    def v1(cls, community: str) -> "SnmpCredentials":
        return cls("v1", community=community)

    @classmethod
    def v3(cls, username: str, auth_protocol: Optional[str] = None, auth_key: Optional[str] = None,
           priv_protocol: Optional[str] = None, priv_key: Optional[str] = None) -> "SnmpCredentials":
        return cls("v3", username=username, auth_protocol=auth_protocol, auth_key=auth_key,
                   priv_protocol=priv_protocol, priv_key=priv_key)

    def __repr__(self) -> str:     # never print secrets
        who = self.username if self.version == "v3" else "community=***"
        return f"SnmpCredentials({self.version}, {who})"


@dataclass
class _Opts:
    port: int = 161
    timeout: float = 2.0
    retries: int = 2
    max_repetitions: int = 25
    stats: dict = field(default_factory=lambda: {"requests": 0, "varbinds": 0})


def _varbind(oid: str, val) -> Varbind:
    """pysnmp value -> lapsemon Varbind (type names as lapsemon.snmp defines them)."""
    from pyasn1.type import univ
    from pysnmp.proto import rfc1902, rfc1905
    oid = oid.lstrip(".")
    if isinstance(val, rfc1905.NoSuchObject):
        return Varbind(oid, NO_SUCH_OBJECT, None)
    if isinstance(val, rfc1905.NoSuchInstance):
        return Varbind(oid, NO_SUCH_INSTANCE, None)
    if isinstance(val, rfc1905.EndOfMibView):
        return Varbind(oid, END_OF_MIB_VIEW, None)
    if isinstance(val, rfc1902.Counter64):
        return Varbind(oid, COUNTER64, int(val))
    if isinstance(val, rfc1902.Counter32):
        return Varbind(oid, COUNTER32, int(val))
    if isinstance(val, rfc1902.TimeTicks):
        return Varbind(oid, TIMETICKS, int(val))
    if isinstance(val, (rfc1902.Gauge32, rfc1902.Unsigned32)):
        return Varbind(oid, GAUGE32, int(val))
    if isinstance(val, rfc1902.IpAddress):
        return Varbind(oid, IP_ADDRESS, ".".join(str(b) for b in val.asOctets()))
    if isinstance(val, rfc1902.Opaque):
        return Varbind(oid, OPAQUE, bytes(val.asOctets()))
    if isinstance(val, univ.Integer):
        return Varbind(oid, INTEGER, int(val))
    if isinstance(val, univ.OctetString):
        return Varbind(oid, OCTET_STRING, bytes(val.asOctets()))
    if isinstance(val, univ.ObjectIdentifier):
        return Varbind(oid, OBJECT_IDENTIFIER, str(val))
    if isinstance(val, univ.Null):
        return Varbind(oid, NULL, None)
    return Varbind(oid, type(val).__name__, str(val))


class PysnmpTransport:
    """lapsemon.snmp.SnmpTransport for a live agent. Not thread-safe; one per device."""

    def __init__(self, host: str, credentials: SnmpCredentials, port: int = 161, timeout: float = 2.0,
                 retries: int = 2, max_repetitions: int = 25):
        self.host = host
        self.name = host
        self.credentials = credentials
        self.opts = _Opts(port, timeout, retries, max_repetitions)
        self._loop = asyncio.new_event_loop()
        self._engine = None
        self._target = None

    # ---- lifecycle ----

    def __enter__(self) -> "PysnmpTransport":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._engine is not None:
            try:
                self._engine.close_dispatcher()
            except Exception:
                pass
            self._engine = None
        if not self._loop.is_closed():
            self._loop.close()

    @property
    def stats(self) -> dict:
        return self.opts.stats

    # ---- pysnmp plumbing ----

    def _run(self, coro):
        return self._loop.run_until_complete(coro)

    async def _setup(self):
        from pysnmp.hlapi.v3arch import asyncio as h
        if self._engine is None:
            self._engine = h.SnmpEngine()
        if self._target is None:
            cls = h.Udp6TransportTarget if ":" in self.host else h.UdpTransportTarget
            self._target = await cls.create((self.host, self.opts.port), timeout=self.opts.timeout,
                                            retries=self.opts.retries)
        return h

    def _auth(self, h, context: Optional[str]):
        c = self.credentials
        if c.version in ("v1", "v2c"):
            community = f"{c.community}@{context}" if context else c.community
            return h.CommunityData(community, mpModel=0 if c.version == "v1" else 1), h.ContextData()
        kwargs = {}
        if c.auth_protocol:
            kwargs["authProtocol"] = getattr(h, _AUTH[c.auth_protocol.lower()])
            kwargs["authKey"] = c.auth_key
        if c.priv_protocol:
            kwargs["privProtocol"] = getattr(h, _PRIV[c.priv_protocol.lower()])
            kwargs["privKey"] = c.priv_key
        ctx = h.ContextData(contextName=context) if context else h.ContextData()
        return h.UsmUserData(c.username, **kwargs), ctx

    def _check(self, err_ind, err_status, err_index) -> None:
        if err_ind:
            raise SnmpConnectionError(f"{self.host}: {err_ind}")
        if err_status and int(err_status) != 2:      # 2 = noSuchName (v1): treat as absent
            raise SnmpConnectionError(f"{self.host}: {err_status.prettyPrint()} at {err_index}")

    # ---- SnmpTransport ----

    def get_items(self, oids: Sequence[str], context: Optional[str] = None) -> list:
        if not oids:
            return []

        async def go():
            h = await self._setup()
            auth, ctx = self._auth(h, context)
            out = []
            for i in range(0, len(oids), 20):         # keep PDUs small
                chunk = oids[i:i + 20]
                self.opts.stats["requests"] += 1
                err_ind, err_status, err_index, vbs = await h.get_cmd(
                    self._engine, auth, self._target, ctx,
                    *[h.ObjectType(h.ObjectIdentity(o.lstrip("."))) for o in chunk],
                    lookupMib=False)
                if err_status and int(err_status) == 2:     # v1 noSuchName: one at a time
                    for o in chunk:
                        out.extend(await self._get_one(h, auth, ctx, o))
                    continue
                self._check(err_ind, err_status, err_index)
                out.extend(_varbind(str(n), v) for n, v in vbs)
            return out
        got = self._run(go())
        self.opts.stats["varbinds"] += len(got)
        return got

    async def _get_one(self, h, auth, ctx, oid):
        self.opts.stats["requests"] += 1
        err_ind, err_status, err_index, vbs = await h.get_cmd(
            self._engine, auth, self._target, ctx, h.ObjectType(h.ObjectIdentity(oid.lstrip("."))),
            lookupMib=False)
        if err_status and int(err_status) == 2:
            return [Varbind(oid.lstrip("."), NO_SUCH_INSTANCE, None)]
        self._check(err_ind, err_status, err_index)
        return [_varbind(str(n), v) for n, v in vbs]

    def walk_items(self, oid: str, context: Optional[str] = None) -> list:
        base = oid.lstrip(".")
        prefix = base + "."

        async def go():
            h = await self._setup()
            auth, ctx = self._auth(h, context)
            out, last, cur = [], None, base
            bulk = self.credentials.version != "v1"
            while True:
                self.opts.stats["requests"] += 1
                if bulk:
                    err_ind, err_status, err_index, vbs = await h.bulk_cmd(
                        self._engine, auth, self._target, ctx, 0, self.opts.max_repetitions,
                        h.ObjectType(h.ObjectIdentity(cur)), lookupMib=False)
                else:
                    err_ind, err_status, err_index, vbs = await h.next_cmd(
                        self._engine, auth, self._target, ctx,
                        h.ObjectType(h.ObjectIdentity(cur)), lookupMib=False)
                if not bulk and err_status and int(err_status) == 2:
                    return out                          # v1 end of view
                self._check(err_ind, err_status, err_index)
                if not vbs:
                    return out
                for name, val in vbs:
                    vb = _varbind(str(name), val)
                    if not (vb.oid == base or vb.oid.startswith(prefix)) or vb.type == END_OF_MIB_VIEW:
                        return out
                    if last is not None and oid_key(vb.oid) <= oid_key(last):
                        return out                      # 'OID not increasing': stop, as snmpwalk does
                    if vb.exists:
                        out.append(vb)
                    last = vb.oid
                cur = last
        got = self._run(go())
        self.opts.stats["varbinds"] += len(got)
        if not got:
            # snmpwalk falls back to a get when the walk returns nothing (a scalar's .0)
            one = self.get_items([base], context=context)
            got = [vb for vb in one if vb.exists]
        return got
