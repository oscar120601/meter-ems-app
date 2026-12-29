"""v0.22.2 補審建議測試：計滿登記失敗不丟讀值、啟動時收緊設定檔權限。"""
import logging
import os
import sqlite3
import stat
import time
from types import SimpleNamespace

import pytest
import uvicorn
from pysnmp.proto.api import v2c
from test_review4 import OID, counter  # noqa: F401
from test_snmp import client, site

from meter_ems import __main__ as cli
from meter_ems import config, files
from meter_ems.snmp import FULL, UPTIME, SnmpWorker
from meter_ems.store import Store

posix = pytest.mark.skipif(os.name == "nt", reason="Windows 用資料夾的權限")
MIN_SITE = """\
site: {name: 測試案場}
clock: false
lines:
- {id: L1, name: L1, host: 127.0.0.1, port: 502, baud: 0, interval_s: 60, slow_interval_s: 300}
devices:
- {id: M1, name: 總表, line: L1, unit: 1, template: dpm-c530}
"""


def test_wrap_db_error_keeps_readings(tmp_path, counter, caplog):  # noqa: F811
    s = site({"energy_kwh": {"oid": OID, "scale": .01}}, address=counter.address)
    st = Store(tmp_path / "a.db")
    st.register(s.point_ids())
    w = SnmpWorker(s.lines[0], s.devices, st.sink)

    def fail_wrapped(*_a, **_kw):
        raise sqlite3.OperationalError("database is locked")

    w.wrapped, w.client = fail_wrapped, client("2c")
    t0, pid = int(time.time()) // 900 * 900 - 900, s.point_ids()[0]
    try:
        with caplog.at_level(logging.ERROR, logger="meter_ems"):
            for i, v in enumerate((FULL - 3000, FULL - 1000, 500)):
                counter.vals |= {OID: v2c.Counter32(v), UPTIME: v2c.TimeTicks(86400 * 30 * 100)}
                mem, _ = w.client.read(counter.address, [OID])
                w.raw |= {(counter.address, k): x for k, x in mem.items()}
                w._watch(t0 + i * 60, [(pid, mem[OID] * .01)])
        assert st.latest[pid] == (t0 + 120, pytest.approx(5.0))
        st.flush()
        rows = st.reader().execute(
            "select ts, v from sample where p=? order by ts", (st.ids[pid],)
        ).fetchall()
        assert len(rows) == 3 and rows[-1] == (t0 + 120, pytest.approx(5.0))
        assert st.reader().execute("select * from meter_event").fetchall() == []
        assert any(pid in r.getMessage() and r.exc_info for r in caplog.records)
        assert "database is locked" in caplog.text
    finally:
        w.client.close()
        st.db.close()


class _DummyCollector:
    def __init__(self, *_a, **_kw):
        self.workers = []

    def start(self):
        pass

    def stop(self):
        pass


@posix
def test_serve_tightens_site_file_permissions(tmp_path, monkeypatch):
    f = tmp_path / "site.yaml"
    f.write_text(MIN_SITE, encoding="utf-8")
    f.chmod(0o644)
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o644
    s = config.load(f)
    st = Store(tmp_path / "site.db")
    monkeypatch.setattr(cli, "Collector", _DummyCollector)
    monkeypatch.setattr(cli, "log_to_file", lambda _folder: None)
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: None)
    args = SimpleNamespace(site=str(f), host="127.0.0.1", port=0, open=False)
    cli.serve(s, st, args)
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600


def test_demo_serve_does_not_touch_site_file(tmp_path, monkeypatch):
    f = tmp_path / "demo.yaml"
    f.write_text(MIN_SITE, encoding="utf-8")
    if os.name != "nt":
        f.chmod(0o644)
    s = config.load(f)
    s.demo = True
    st = Store(tmp_path / "demo.db")
    touched = []
    real_only_me = files.only_me
    monkeypatch.setattr(files, "only_me", lambda p: (touched.append(str(p)), real_only_me(p)))
    monkeypatch.setattr(cli, "Collector", _DummyCollector)
    monkeypatch.setattr(cli, "log_to_file", lambda _folder: None)
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: None)
    args = SimpleNamespace(site=str(f), host="127.0.0.1", port=0, open=False)
    cli.serve(s, st, args)
    assert str(f) not in touched
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o644
