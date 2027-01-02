"""打包好的程式真的從舊資料夾帶入一次。用法：python packaging/bring_test.py <執行檔>

新舊兩份外面都多包一層，和 Windows「全部解壓縮」一樣，要能自動找到。舊資料夾用模擬的內容；新資料夾是執行檔那個資料夾的副本，原本的不動。
"""
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from meter_ems.accounts import Accounts  # noqa: E402
from meter_ems.store import Store  # noqa: E402

exe, home = Path(sys.argv[1]).resolve(), Path(tempfile.mkdtemp(prefix="bring "))
old, new, url = home / "電表 舊版/MeterEMS", home / "電表 新版/MeterEMS", "http://127.0.0.1:8600/api/"
SITE = """# 自己寫的說明
site: {name: 帶入測試}
lines: [{id: A, name: 甲, host: 127.0.0.1, port: 9}]
devices: [{id: a1, line: A, unit: 1, template: dpm-c530, name: 一號}]
"""


def ask(path, body=None):
    r = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), {"X-EMS": "1", "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(r, timeout=10))


def until(what, fn, s=180):
    end = time.time() + s
    while time.time() < end:
        try:
            if x := fn():
                print("OK:", what, flush=True)
                return x
        except OSError:
            pass
        time.sleep(1)
    sys.exit(f"失敗：{what}")


def files():
    return {str(p.relative_to(old)): (p.stat().st_mtime_ns, p.read_bytes()) for p in old.rglob("*") if p.is_file()}


(old / "sites").mkdir(parents=True)
(old / "sites/site.yaml").write_text(SITE, encoding="utf-8")
st = Store(old / "data/site.db")
st.register(["a1:power_kw"])
st.db.executemany("insert into agg15 values(1,?,1,1,1,1,15)", [(1_790_000_100 + i * 900,) for i in range(5000)])
st.db.commit()
st.db.close()
Accounts(old / "data").add("boss", "password-123", "admin")
was = files()
shutil.copytree(exe.parent, new, symlinks=True)
p = subprocess.Popen([str(new / exe.name), "start"], cwd=new)
try:
    boot = until("試用模式已啟動", lambda: ask("health"))["boot"]
    assert ask("bring/load", {})["ok"], "沒有帶入的入口"
    l = ask("bring/list", {"path": ""})
    assert Path(l["path"]).samefile(home), f"清單開始的位置不對：{l['path']}"
    assert any(d["old"] for d in ask("bring/list", {"path": str(old.parent)})["dirs"]), "清單沒有標出舊版"
    n = ask("bring/near", {})
    print("自動找到：", n, flush=True)
    assert any(x["name"] == "帶入測試" and x["last"] and Path(x["path"]).samefile(old) for x in n["items"]), "沒有自動找到舊版"
    i = ask("bring/check", {"path": str(old)})
    assert i["name"] == "帶入測試" and i["users"] == 1 and i["last"], i
    ask("bring/start", {"path": str(old)})
    until("帶入後重新啟動", lambda: ask("health")["boot"] != boot)
    assert ask("login", {"name": "boss", "password": "password-123"})["ok"]
    assert (new / "sites/site.yaml").read_text(encoding="utf-8") == SITE
    c = sqlite3.connect(new / "data/site.db")
    assert c.execute("select count(*) from agg15").fetchone()[0] == 5000, "歷史資料的筆數不對"
    c.close()
    assert files() == was, "舊資料夾被改動了"
    print("OK: 資料都在，舊資料夾沒有改動")
finally:
    if sys.platform == "win32":                     # 看守的程式和收集的程式一起結束
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    else:
        p.terminate()
    p.wait(60)


def gone():
    try:
        ask("health")
    except OSError:
        return True


until("已停止", gone, 60)
