"""指令：start 有 site.yaml 就收集、沒有就試用（預設）｜demo 試用｜run 正式收集｜check 檢查設定｜test 實際讀一次｜api-key 對外 API 金鑰｜import-csv 匯入長時記錄｜import-table 對照表轉設定檔"""
from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

from . import config, files, importers, scratch
from .errors import CommError
from .files import Lock
from .scheduler import Collector, WARN_LOAD
from .store import Store
from .templates import ConfigError
from .watch import AGAIN

FROZEN = getattr(sys, "frozen", False)           # 免安裝版：設定和資料放在執行檔旁邊
ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("METER_EMS_DATA") or ROOT / "data")
DEMO = ROOT / "sites" / "demo.yaml"
SHUT_S = 35                                      # 關閉時最多等其他部分多久，要比 watch.END_S 短
SELF = [sys.executable] if FROZEN else [sys.executable, "-m", "meter_ems"]


def print_load(col: Collector) -> bool:
    print(f"{'線路':<24}{'設備':>4}{'一輪':>9}{'週期':>8}{'估計負載':>8}")
    ok = True
    for w in col.workers:
        e, ln = w.estimate, w.line
        if e["load"] is None:
            print(f"{ln.name:<24}{len(w.devices):>6}      設備主動送資料，不必輪詢；每 {ln.interval_s:.0f} 秒存一筆")
            continue
        note = ""
        if e["load"] > WARN_LOAD:
            ok = False
            note = f"  ⚠ 偏高，建議 interval_s 改 {e['suggest_s']}" if e["suggest_s"] else "  ⚠ 偏高，請把設備分到其他線路"
        print(f"{ln.name:<24}{len(w.devices):>6}{e['round_s']:>9.1f} 秒{ln.interval_s:>6.0f} 秒{e['load']:>9.0%}{note}")
    return ok


def try_read(site) -> bool:
    """每台設備實際讀一次並印出讀值，不寫資料庫。"""
    got: dict[str, float] = {}
    col = Collector(site, lambda _t, rows: got.update(rows))
    try:
        return _try_read(col, got)
    finally:
        for w in col.workers:
            w.stop()
            if not w.is_alive() and w.jobs:
                w.client.close()


def _try_read(col, got) -> bool:
    import time

    from .quantities import QUANTITIES
    pushed = [w for w in col.workers if not w.jobs]
    for w in pushed:
        w.start()
    for w in col.workers:
        for j in w.jobs:
            if not w.down_error:                    # 連不到伺服器或閘道器，就不必再試其他設備
                w._run(j)
    if pushed:
        wait = min(120, max(w.line.interval_s for w in pushed) + 5)
        print(f"等 MQTT 設備送資料（最多 {wait:.0f} 秒）…")
        end = time.time() + wait
        while time.time() < end and any(d["state"] != "ok" for w in pushed for d in w.device_status()):
            time.sleep(0.5)
        for w in pushed:
            w.emit()
    ok = True
    for w in col.workers:
        print(f"\n{w.line.name}")
        state = {d["id"]: d for d in w.device_status()}
        for d in w.devices:
            err = state[d.id]["error"]
            print(f"  {d.name}" + (f"：✗ {err}" if err else ""))
            for c in d.circuits:
                for q in c.points:
                    v, m = got.get(f"{c.id}:{q}"), QUANTITIES[q]
                    ok &= v is not None
                    if v is not None or not err:
                        print(f"    {c.name}　{m.name}　" + (f"{v:.{max(m.digits, 1)}f} {m.unit}" if v is not None else "✗ 沒有讀到"))
    print("\n全部讀到。" if ok else "\n有點位沒讀到，請核對上面標 ✗ 的項目。")
    return ok


def user(a) -> int:
    from .accounts import ROLES, Accounts
    acc, name = Accounts(a.data), a.name.strip()
    try:
        if a.action == "list":
            for u in acc.users():
                st = u["status_name"] + (f"，至 {u['until']}" if u.get("until") else "")
                print(f"{u['created']:<18}{u['role_name']}　{u['name']}（{st}）")
            return 0
        if not name:
            raise ValueError("請寫帳號名稱，例如 user add oscar")
        if a.action == "remove":
            acc.remove(name)
            print(f"已刪除「{name}」，立即生效。")
            return 0
        if a.action == "disable":
            acc.disable(name)
            print(f"已停用「{name}」，原本的登入立即失效。")
            return 0
        if a.action == "enable":
            acc.enable(name)
            print(f"已啟用「{name}」，請重新登入。")
            return 0
        pw = os.environ.get(a.password_env, "") if a.password_env else getpass.getpass("密碼（輸入時不會顯示）：")
        if not a.password_env and getpass.getpass("再輸入一次：") != pw:
            raise ValueError("兩次輸入的密碼不一樣")
        if a.action == "add":
            role = a.role or ("viewer" if acc.enabled else "admin")
            acc.add(name, pw, role)
            print(f"已建立{ROLES[role]}「{name}」，立即生效。")
        else:
            acc.update(name, a.role, pw)
            print(f"已更換「{name}」的密碼，原本的登入都會失效。")
        return 0
    except (ValueError, OSError) as e:
        raise ConfigError(str(e)) from None


def api_key(a) -> int:
    from .api import Keys
    keys = Keys(a.data)
    try:
        if a.action == "list":
            for k in keys.load():
                print(f"{k.get('created', ''):<18}{k['name']}")
            return 0
        if not a.name.strip():
            raise ValueError("請寫金鑰名稱，例如 api-key add PowerBI")
        if a.action == "add":
            print(f"金鑰（只顯示這一次，請立刻存好）：\n{keys.add(a.name.strip())}")
            return 0
        if keys.remove(a.name.strip()):
            print(f"已停用「{a.name.strip()}」，立即生效。")
            return 0
        raise ValueError(f"沒有叫「{a.name.strip()}」的金鑰")
    except (ValueError, OSError) as e:
        raise ConfigError(str(e)) from None


def log_to_file(folder: Path) -> None:
    """紀錄寫進 ems.log，滿了就換一份，最多留 5 份，不會把硬碟寫滿。"""
    from logging.handlers import RotatingFileHandler
    root = logging.getLogger()
    try:
        h = RotatingFileHandler(folder / "ems.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    except OSError as e:
        logging.warning("不能寫紀錄檔（%s），只顯示在畫面上", e)
        return
    h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    if os.environ.get("METER_EMS_QUIET"):           # 背景執行時沒有人看畫面，不必再寫一份
        root.handlers.clear()
    root.addHandler(h)


def shut(parts, store) -> None:
    """正常關閉：先叫大家停，再一起等，最後一定要把資料寫完。"""
    ts = []
    for x in parts:
        if x is not None:
            def one(x=x):
                try:
                    x.stop()
                except Exception:
                    logging.exception("關閉時出錯，繼續關閉其他部分")
            ts.append(threading.Thread(target=one, daemon=True))
            ts[-1].start()
    end = time.monotonic() + SHUT_S
    for t in ts:
        t.join(max(0, end - time.monotonic()))
    store.close()


def serve(site, store, args) -> bool:
    """開始收集和提供畫面，直到被關掉。回傳 True 表示設定改好了，要重新啟動。"""
    import uvicorn

    from .accounts import Accounts
    from .backup import Backup
    from .hostclock import HostClock
    from .server import create_app
    from .watch import follow_parent
    store.register(site.point_ids())
    if not site.demo:
        if getattr(args, "site", None):
            files.only_me(args.site)
        log_to_file(Path(store.path).parent)
    col = Collector(site, store.sink, store.wrapped)
    print_load(col)
    bk = Backup(site, store.path, None if site.demo else args.site)
    hc = HostClock(site.clock) if not site.demo else None       # 試用模式不連外
    again = threading.Event()

    def restart():
        again.set()
        srv.should_exit = True
    setup = getattr(args, "setup", None) or (None if site.demo else args.site)
    app = create_app(site, store, col, backup=bk, hostclock=hc, site_file=None if site.demo else args.site, setup_file=setup, restart=restart if getattr(args, "sites", None) else None,
                     data=getattr(args, "data", None))      # 草稿放這裡：試用模式的資料庫在暫存資料夾，關掉就沒了
    srv = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, log_level="warning"))
    app.state.history.note()
    up = app.state.uptime
    store.start()
    for x in up.begin():
        app.state.alerts.record(*x)
    up.start()
    col.start()
    app.state.alerts.start()
    app.state.mail.start()
    if not site.demo:                               # 試用模式不連外
        app.state.weather.start()
    bk.start()
    if hc:
        hc.start()
    url = f"http://127.0.0.1:{args.port}"
    print(f"\n畫面：{url}　（按 Ctrl+C 結束）")
    if args.host == "0.0.0.0":
        try:
            if not Accounts(Path(store.path).parent).enabled:
                print("⚠ 還沒有建立帳號，同網段的人都能看到畫面。請在這台電腦的畫面按「帳號」建立管理者。")
                if setup:
                    print(f"從別台電腦或容器版使用設定精靈時，要輸入設定碼：{app.state.wizard.code}", flush=True)
        except ValueError as e:
            print(f"⚠ {e}。修好之前沒有人能登入。")
    if args.open:
        threading.Timer(1.5, webbrowser.open, (url,)).start()
    try:
        if getattr(args, "child", False):
            follow_parent(lambda: setattr(srv, "should_exit", True))
        try:
            srv.run()
        except SystemExit:
            raise ConfigError(f"連接埠 {args.port} 打不開，可能已經有別的程式在用。如果舊版的電表 EMS 還開著，請先關掉舊版；不是的話，請關掉那個程式，或用 --port 換一個") from None
    except KeyboardInterrupt:
        pass
    finally:
        shut((hc, app.state.weather, app.state.mail, app.state.alerts, bk, col, up), store)
    return again.is_set()


def demo(site, a) -> bool:
    """試用模式，資料都放在暫存資料夾，結束就清掉。回傳 True 表示設定精靈存好 site.yaml 了。"""
    from .api import Keys
    from .sim import SimSite, seed_extras, seed_history
    site.demo = True
    scratch.sweep()
    sim, store = SimSite(site, dead=set(a.dead)), None
    home = scratch.make()
    try:
        for lid, (h, p) in sim.start().items():
            ln = next(x for x in site.lines if x.id == lid)
            ln.host, ln.port = h, p
        store = Store(home / "demo.db", site.raw_days, site.trend_min, site.trend_max)
        store.register(site.point_ids())
        print("正在產生 30 天的模擬歷史…")
        seed_history(site, store, sim)
        seed_extras(site, store)
        print(f"試用 API 金鑰（關掉程式就失效）：{Keys(home).add('試用')}")
        return serve(site, store, a)
    finally:
        sim.stop()
        if store:
            store.close()                           # 還沒開始提供畫面就停下時才需要，已經關過也沒關係
        scratch.drop(home)


def alert_test(site) -> int:
    """每個通知管道各送一則測試訊息。"""
    from .notice_settings import hello
    from .notify import SendError
    if not site.alerts.channels:
        raise ConfigError("設定檔的 alerts 還沒有寫 email 或 line")
    ok = True
    for ch in site.alerts.channels:
        try:
            ch.send(*hello(site), f"test-{time.time()}")
            print(f"✓ {ch.name}：已送出，請確認 {len(ch.to)} 個對象都有收到")
        except SendError as e:
            ok = False
            print(f"✗ {ch.name}：{e}")
    return 0 if ok else 2


def snmp_scan(a) -> int:
    from .snmp import SnmpClient, scan
    if Path(a.out).exists():
        raise ConfigError(f"{a.out} 已經存在，請換個檔名")
    o = {"version": a.version, "username": a.username, "auth": a.auth, "priv": a.priv}
    for k, name in (("auth", "驗證"), ("priv", "加密")):
        if o[k]:
            env = getattr(a, f"{k}_password_env")
            o[f"{k}_password"] = os.environ.get(env, "") if env else getpass.getpass(f"SNMPv3 {name}密碼：")
    config.check_snmp(o, "snmp-scan")
    client, rows = SnmpClient(community=a.community, **o), []
    try:
        for t in a.target:
            print(f"從 {t} 找點位…")
            try:
                rows += scan(client, t, a.start)
            except CommError as e:
                print(f"{t}：{e}")
    finally:
        client.close()
    if not rows:
        print("沒有找到數值點位。")
        return 2
    importers.write_csv(rows, a.out)
    print(f"找到 {len(rows)} 個點位，已存到 {a.out}")
    return 0


def weather_test(site) -> int:
    from .weather import Weather
    if not site.weather or not site.weather.key:
        raise ConfigError("設定檔的 weather 沒有寫授權碼（key）")
    with tempfile.TemporaryDirectory() as tmp:
        w = Weather(site.weather, Path(tmp), lambda t: int((t + 8 * 3600) // 86400 * 86400 - 8 * 3600))
        w.update()
    day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t + 8 * 3600))
    if site.weather.station:
        past = w.past()
        print(f"測站 {site.weather.station}：{len(w.obs)} 個小時的氣溫" + (f"，最新 {w.obs[max(w.obs)]:.1f} °C" if w.obs else "") + (f"，有 {len(past)} 個整天" if past else ""))
    if site.weather.place:
        by: dict[str, list] = {}
        for t, v in w.ahead.items():
            by.setdefault(day(t), []).append(v)
        print(f"{site.weather.place}預報：" + ("、".join(f"{d} {sum(v) / len(v):.1f} °C" for d, v in sorted(by.items())) or "沒有"))
    if w.error:
        print(f"有問題：{w.error}")
    return 2 if w.error else 0


def setup_console() -> None:
    if sys.platform == "win32":
        try:                                        # 讓英文版 Windows 的主控台也能顯示中文
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            for s in (sys.stdout, sys.stderr):
                s.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass
    for s in (sys.stdout, sys.stderr):              # 印不出的字用 ? 代替，不要中斷
        if hasattr(s, "reconfigure"):
            s.reconfigure(errors="replace")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv or not FROZEN:
        return cli(argv or ["start", "--open"])
    try:                                            # 雙擊 exe：出錯時視窗要留著，才看得到原因
        code = cli(["start", "--open"])
    except Exception:
        logging.exception("程式發生錯誤")
        code = 1
    if code:
        input("按 Enter 關閉…")
    return code


def cli(argv) -> int:
    setup_console()
    ap = argparse.ArgumentParser(prog="meter_ems", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start", "demo", "run"):
        p = sub.add_parser(name)
        if name == "start":
            p.add_argument("--sites", default=str(ROOT / "sites"), help="放 site.yaml 的資料夾")
            p.add_argument("--data", default=str(ROOT / "data"), help="放資料庫的資料夾")
            p.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
        else:
            p.add_argument("--site", default=str(DEMO), required=name == "run")
        p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 讓同網段的電腦也能看")
        p.add_argument("--port", type=int, default=8600)
        p.add_argument("--open", action="store_true", help="自動開瀏覽器")
        if name == "run":
            p.add_argument("--db", help="資料庫檔案，預設放在 data/ 並用設定檔的檔名")
        if name == "demo":
            p.add_argument("--dead", action="append", default=[], help="模擬這台設備沒回應")
    p = sub.add_parser("autostart", help="開機自動啟動：on 設定、off 取消、status 查看")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 讓同網段的電腦也能看")
    p.add_argument("--port", type=int, default=8600)
    p = sub.add_parser("check")
    p.add_argument("--site", required=True)
    p = sub.add_parser("test", help="每台設備實際讀一次，印出讀值")
    p.add_argument("--site", required=True)
    p.add_argument("--data", default=str(DATA), help="放資料庫的資料夾，用來檢查是不是正在收集")
    p.add_argument("--force", action="store_true", help="正在收集時也要測試（會和收集搶同一條線路）")
    p = sub.add_parser("api-key", help="對外唯讀 API 的金鑰：建立、列出、停用")
    p.add_argument("action", choices=["add", "list", "remove"])
    p.add_argument("name", nargs="?", default="", help="金鑰名稱，例如 PowerBI")
    p.add_argument("--data", default=str(ROOT / "data"), help="放資料庫的資料夾")
    p = sub.add_parser("user", help="登入帳號：建立、列出、改密碼、刪除、停用、啟用")
    p.add_argument("action", choices=["add", "list", "password", "remove", "disable", "enable"])
    p.add_argument("name", nargs="?", default="", help="帳號名稱")
    p.add_argument("--role", choices=["admin", "engineer", "viewer"], help="admin 管理者、engineer 工程人員、viewer 檢視者")
    p.add_argument("--password-env", default="", help="放密碼的環境變數名稱，沒寫就會詢問")
    p.add_argument("--data", default=str(ROOT / "data"), help="放資料庫的資料夾")
    p = sub.add_parser("alert-test", help="送一則測試通知，確認 Email 和 LINE 設定正確")
    p.add_argument("--site", required=True)
    p = sub.add_parser("weather-test", help="抓一次中央氣象署的資料，確認授權碼、縣市和測站正確")
    p.add_argument("--site", required=True)
    p = sub.add_parser("backup", help="立刻備份一次，收集中也可以執行")
    p.add_argument("--site", required=True)
    p.add_argument("--db", help="資料庫檔案，預設在 data/ 並用設定檔的檔名")
    p = sub.add_parser("restore", help="從備份還原資料庫，要先關掉程式")
    p.add_argument("folder", help="備份的日期資料夾，例如 data/backups/20261225")
    p.add_argument("--data", default=str(ROOT / "data"), help="放資料庫的資料夾")
    p.add_argument("--name", default="site.db", help="資料庫檔名")
    p = sub.add_parser("opcua-scan", help="列出 OPC UA 伺服器上的數值點位，存成 CSV")
    p.add_argument("--url", required=True, help="例如 opc.tcp://192.168.1.20:4840")
    p.add_argument("--out", required=True)
    p.add_argument("--start", default="", help="從哪個節點開始找，例如 ns=2;s=Plant1")
    p.add_argument("--username", default="")
    p.add_argument("--password-env", default="", help="放密碼的環境變數名稱，沒寫就會詢問")
    p.add_argument("--security", default="", help="加密方式，例如 Basic256Sha256")
    p.add_argument("--cert", default="")
    p.add_argument("--key", default="")
    p = sub.add_parser("opcua-import", help="填好的點位 CSV 轉成設定檔")
    p.add_argument("table")
    p.add_argument("--url", required=True)
    p.add_argument("--name", required=True, help="案場名稱")
    p.add_argument("--out", required=True)
    p = sub.add_parser("snmp-scan", help="列出一台 SNMP 設備上的數值點位，存成 CSV")
    p.add_argument("--target", required=True, action="append", help="設備 IP，可以重複寫好幾台")
    p.add_argument("--out", required=True)
    p.add_argument("--start", default="", help="從哪個 OID 開始找；沒寫就找 UPS、感測器標準點位和廠牌自己的點位")
    p.add_argument("--version", choices=["1", "2c", "3"], default="2c")
    p.add_argument("--community", default="public")
    p.add_argument("--username", default="", help="SNMPv3 使用者")
    p.add_argument("--auth", default="", help="SNMPv3 驗證方式，例如 SHA")
    p.add_argument("--priv", default="", help="SNMPv3 加密方式，例如 AES")
    p.add_argument("--auth-password-env", default="", help="放驗證密碼的環境變數名稱，沒寫就會詢問")
    p.add_argument("--priv-password-env", default="", help="放加密密碼的環境變數名稱，沒寫就會詢問")
    p = sub.add_parser("snmp-import", help="填好的 SNMP 點位 CSV 轉成設定檔")
    p.add_argument("table")
    p.add_argument("--name", required=True, help="案場名稱")
    p.add_argument("--out", required=True)
    p = sub.add_parser("opcua-cert", help="產生連加密 OPC UA 伺服器用的憑證")
    p.add_argument("--out", required=True, help="放憑證的資料夾")
    p = sub.add_parser("import-csv")
    p.add_argument("--site", required=True)
    p.add_argument("--db")
    p.add_argument("csv", nargs="+")
    p = sub.add_parser("bacnet-scan", help="找出區網上的 BACnet 設備和點位，存成 CSV")
    p.add_argument("--out", required=True)
    p.add_argument("--bind", default="", help="本機 IP／遮罩，例如 192.168.1.5/24")
    p.add_argument("--bacnet-port", type=int, default=47808)
    p.add_argument("--target", default="", help="只掃這一台，例如 192.168.1.50；廣播過不去時用")
    p.add_argument("--foreign", default="", help="跨網段時的 BBMD 位址")
    p = sub.add_parser("bacnet-import", help="填好迴路名稱的掃描 CSV 轉成設定檔")
    p.add_argument("table")
    p.add_argument("--name", required=True, help="案場名稱")
    p.add_argument("--out", required=True)
    p = sub.add_parser("import-table")
    p.add_argument("table")
    p.add_argument("--name", required=True, help="案場名稱")
    p.add_argument("--host", action="append", default=[], help="閘道器 IP，例如 GW-01=192.168.1.21")
    p.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        if a.cmd == "start":
            f = Path(a.sites) / "site.yaml"
            if f.exists() and not a.child:          # 正式收集：另外有一個程式看著，當掉會自動重啟
                from .watch import Watcher, ask
                if ask(a.port, 3) is not None:
                    print(f"電表 EMS 已經在執行：http://127.0.0.1:{a.port}")
                    if a.open:
                        webbrowser.open(f"http://127.0.0.1:{a.port}")
                    return 0
                return Watcher([*SELF, *argv, "--child"], a.port).run()
            if f.exists():
                a.cmd, a.site, a.db = "run", str(f), str(Path(a.data) / "site.db")
            else:
                print(f"找不到 {f}，進入試用模式（模擬資料）。")
                a.cmd, a.site, a.dead, a.setup = "demo", str(DEMO), [], str(f)
        if a.cmd == "bacnet-scan":
            from .bacnet import BacnetClient, scan, write_csv
            if Path(a.out).exists():
                raise ConfigError(f"{a.out} 已經存在，請換個檔名")
            client = BacnetClient(a.bind, a.bacnet_port, foreign=a.foreign, target=a.target.split(":")[0])
            print(f"從 {client.address} 搜尋 BACnet 設備…")
            rows = scan(client, a.target)
            client.close()
            if not rows:
                print("沒有找到設備。請確認 --bind 是和設備同網段的網卡，或用 --target 直接指定設備 IP。")
                return 2
            write_csv(rows, a.out)
            print(f"找到 {len({r['設備編號'] for r in rows})} 台設備、{len(rows)} 個點位，已存到 {a.out}")
            return 0
        if a.cmd == "snmp-scan":
            return snmp_scan(a)
        if a.cmd == "opcua-cert":
            from .opcua import make_cert
            cert, key = make_cert(a.out)
            print(f"已產生 {cert} 和 {key}。第一次連線後，請到 OPC UA 伺服器端信任「meter-ems」這張憑證。")
            return 0
        if a.cmd == "opcua-scan":
            from .opcua import OpcUaClient, scan
            if Path(a.out).exists():
                raise ConfigError(f"{a.out} 已經存在，請換個檔名")
            pw = None
            if a.username:
                pw = os.environ.get(a.password_env) if a.password_env else getpass.getpass("OPC UA 密碼：")
            client = OpcUaClient(a.url, 5, a.username, pw, a.security, a.cert, a.key)
            print(f"從 {a.url} 找點位…")
            try:
                rows = scan(client, a.start)
            finally:
                client.close()
            if not rows:
                print("沒有找到數值點位。")
                return 2
            importers.write_csv(rows, a.out)
            print(f"找到 {len(rows)} 個點位，已存到 {a.out}")
            return 0
        if a.cmd in ("import-table", "bacnet-import", "opcua-import", "snmp-import"):
            out = Path(a.out)
            if out.exists():
                raise ConfigError(f"{out} 已經存在，請換個檔名")
            if a.cmd == "bacnet-import":
                from .bacnet import site_from_scan
                d, notes = site_from_scan(a.table, a.name)
            elif a.cmd == "opcua-import":
                from .opcua import site_from_scan
                d, notes = site_from_scan(a.table, a.name, a.url)
            elif a.cmd == "snmp-import":
                from .snmp import site_from_scan
                d, notes = site_from_scan(a.table, a.name)
            else:
                d, notes = importers.site_from_table(a.table, a.name, dict(h.split("=", 1) for h in a.host))
            config.parse(d)
            out.write_text(importers.dump_yaml(d), encoding="utf-8")
            print(f"已建立 {out}：{len(d['lines'])} 條線路、{len(d['devices'])} 台設備")
            print("\n".join(notes))
            return 0
        if a.cmd == "autostart":
            from . import autostart
            if a.action == "on" and not (ROOT / "sites" / "site.yaml").is_file():
                raise ConfigError(f"還沒有 {ROOT / 'sites' / 'site.yaml'}，設定好案場再開啟自動啟動")
            try:
                print(autostart.on([*SELF, "start", "--host", a.host, "--port", str(a.port)], ROOT) if a.action == "on" else getattr(autostart, a.action)())
            except (ValueError, OSError) as e:
                raise ConfigError(str(e)) from None
            return 0
        if a.cmd == "user":
            return user(a)
        if a.cmd == "api-key":
            return api_key(a)
        if a.cmd == "restore":
            from .backup import restore
            print("\n".join(restore(Path(a.folder), Path(a.data), a.name)))
            return 0
        site = config.load(a.site)
        if a.cmd == "alert-test":
            return alert_test(site)
        if a.cmd == "weather-test":
            return weather_test(site)
        if a.cmd == "backup":
            from .backup import Backup
            db = Path(a.db or ROOT / "data" / f"{Path(a.site).stem}.db")
            if not db.is_file():
                raise ConfigError(f"找不到資料庫 {db}")
            try:
                print(f"已備份到 {Backup(site, db, a.site).run()}")
            except ValueError as e:
                raise ConfigError(str(e)) from None
            return 0
        if a.cmd == "check":
            print(f"{site.name}：{len(site.lines)} 條線路、{len(site.devices)} 台設備、{len(site.circuits)} 個迴路、{len(site.point_ids())} 個點位\n")
            return 0 if print_load(Collector(site, None)) else 2
        if a.cmd == "test":
            lock = Lock(Path(a.data) / f"{Path(a.site).stem}.db")
            if not a.force and not lock.take():
                raise ConfigError("電表 EMS 正在收集，同時測試會在 RS-485 上互相干擾。請先關掉收集程式；讀值也可以直接看「點位與通訊」頁。一定要測試就加 --force")
            try:
                return 0 if try_read(site) else 2
            finally:
                lock.release()
        if a.cmd == "demo":
            with scratch.ends_cleanly():
                again = demo(site, a)
            return cli([x for x in argv if x != "--open"]) if again else 0       # 設定精靈存好 site.yaml 了：改成正式收集
        db = Path(a.db or ROOT / "data" / f"{Path(a.site).stem}.db")
        if a.cmd == "run":
            lock = Lock(db)
            if not lock.take():
                raise ConfigError("已經有一個電表 EMS 在用這個資料庫收集，或正在測試。請先關掉它")
            try:
                with scratch.ends_cleanly():
                    again = serve(site, Store(db, site.raw_days, site.trend_min, site.trend_max), a)
            finally:
                lock.release()
            return AGAIN if again else 0
        store = Store(db, site.raw_days, site.trend_min, site.trend_max)
        store.register(site.point_ids())
        for f in a.csv:
            r = importers.import_longterm(site, store, f)
            print(f"{f}：{r['rows']} 列，匯入 {r['imported']} 列" + (f"；對不到的識別碼：{'、'.join(r['unknown'])}" if r["unknown"] else ""))
        store.close()
        return 0
    except CommError as e:
        print(f"通訊失敗：{e}", file=sys.stderr)
        return 1
    except ConfigError as e:
        print(f"設定有誤：{e}", file=sys.stderr)
        return 1
    except FileNotFoundError as e:
        print(f"找不到檔案：{e.filename}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
