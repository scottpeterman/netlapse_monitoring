"""PysnmpTransport against a real agent: snmpsim serving a recording on loopback.

Skipped when snmpsim is not installed (pip install snmpsim). snmpsim refuses to
run as root, so as root it runs as nobody, from a world-readable temp dir.
"""

import os
import shutil
import socket
import subprocess
import tempfile
import time

import pytest

from lapsemon.recorded import RecordedProbe, parse_snmprec
from lapsemon.snmp import Probe

pytest.importorskip("pysnmp")
RESPONDER = shutil.which("snmpsim-command-responder")
pytestmark = pytest.mark.skipif(RESPONDER is None, reason="snmpsim not installed")

# snmpsim answers GETNEXT in file order, so a recording must be sorted by OID
RECORDING = """1.3.6.1.2.1.1.1.0|4|Test agent
1.3.6.1.2.1.1.2.0|6|1.3.6.1.4.1.30065.1.3011.7280.48.6
1.3.6.1.2.1.1.3.0|67|8640123
1.3.6.1.2.1.1.5.0|4|lab-sw1
""" + "".join(f"1.3.6.1.2.1.2.2.1.2.{i}|4|Ethernet{i}\n" for i in range(1, 61)) \
    + "".join(f"1.3.6.1.2.1.2.2.1.5.{i}|66|1000000000\n" for i in range(1, 61)) \
    + """1.3.6.1.2.1.31.1.1.1.6.1|70|18446744073709551615
1.3.6.1.4.1.99.1.0|4x|00ff10
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def agent():
    data = tempfile.mkdtemp(prefix="lapsemon-snmpsim-")
    cache = os.path.join(data, "cache")
    os.makedirs(os.path.join(data, "rec"))
    os.makedirs(cache)
    with open(os.path.join(data, "rec", "lab.snmprec"), "w") as f:
        f.write(RECORDING)
    with open(os.path.join(data, "rec", "lab@10.snmprec"), "w") as f:
        f.write("1.3.6.1.2.1.17.4.3.1.2.0.28.115.170.187.204|2|7\n")
    for root, dirs, files in os.walk(data):
        os.chmod(root, 0o777)
        for n in files:
            os.chmod(os.path.join(root, n), 0o644)
    port = _free_port()
    cmd = [RESPONDER, f"--data-dir={data}/rec", f"--agent-udpv4-endpoint=127.0.0.1:{port}",
           f"--cache-dir={cache}"]
    if os.geteuid() == 0:
        cmd += ["--process-user=nobody", "--process-group=nogroup"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    from lapsemon.transport import PysnmpTransport, SnmpConnectionError, SnmpCredentials
    deadline = time.monotonic() + 30
    while True:
        try:
            with PysnmpTransport("127.0.0.1", SnmpCredentials.v2c("lab"), port=port, timeout=0.5, retries=0) as t:
                if t.get_items(["1.3.6.1.2.1.1.5.0"])[0].exists:
                    break
        except SnmpConnectionError:
            pass
        if time.monotonic() > deadline or proc.poll() is not None:
            proc.kill()
            pytest.skip("snmpsim did not start")
        time.sleep(0.5)
    yield port
    proc.kill()
    proc.wait()
    shutil.rmtree(data, ignore_errors=True)


def _transport(port, community="lab", **kw):
    from lapsemon.transport import PysnmpTransport, SnmpCredentials
    return PysnmpTransport("127.0.0.1", SnmpCredentials.v2c(community), port=port, **kw)


def test_live_matches_recording(agent):
    rec = RecordedProbe(parse_snmprec(RECORDING))
    with _transport(agent, max_repetitions=7) as t:
        live = Probe(t)
        for oid in ("1.3.6.1.2.1.2.2.1.2", "1.3.6.1.2.1.2.2.1", "1.3.6.1.2.1.31.1.1.1.6", "1.3.6.1.4.1.99"):
            assert live.walk_items(oid) == rec.walk_items(oid), oid
        assert live.get_items(["1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.1.9.0"]) == \
            rec.get_items(["1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.1.9.0"])
        assert t.stats["requests"] > 10                 # 60-row walk in GETBULK pages of 7


def test_scalar_walk_and_context(agent):
    with _transport(agent) as t:
        assert [v.value for v in t.walk_items("1.3.6.1.2.1.1.5.0")] == [b"lab-sw1"]
        assert t.walk_items("1.3.6.1.2.1.17.4.3.1.2") == []
        assert [v.value for v in t.walk_items("1.3.6.1.2.1.17.4.3.1.2", context="10")] == [7]


def test_no_answer_raises(agent):
    from lapsemon.transport import SnmpConnectionError
    with _transport(agent, community="wrong", timeout=0.3, retries=0) as t:
        with pytest.raises(SnmpConnectionError):
            t.get_items(["1.3.6.1.2.1.1.5.0"])


def test_credentials_repr_hides_secrets():
    from lapsemon.transport import SnmpCredentials
    assert "s3cret" not in repr(SnmpCredentials.v2c("s3cret"))
    assert "k3y" not in repr(SnmpCredentials.v3("mon", "sha", "k3y", "aes", "k3y"))
