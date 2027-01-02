"""實際設定一次開機自動啟動，強制結束收集程式，確認會自己回來，再取消。用法：python packaging/autostart_test.py <執行檔>"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from meter_ems import autostart  # noqa: E402

exe = os.path.abspath(sys.argv[1])
WIN = sys.platform == "win32"


def healthy() -> bool:
    try:
        return json.load(urllib.request.urlopen("http://127.0.0.1:8600/api/health", timeout=5))["ok"]
    except (OSError, ValueError):
        return False


def wait(want: bool, s: int, what: str) -> None:
    end = time.time() + s
    while healthy() != want:
        if time.time() > end:
            sys.exit(f"失敗：{what}")
        time.sleep(1)
    print("OK:", what)


def collectors() -> list[int]:
    """收集用的子程序（參數帶 --child）。"""
    if WIN:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | ? { $_.CommandLine -like '*--child*' -and $_.Name -eq 'MeterEMS.exe' } | % ProcessId"], capture_output=True, text=True).stdout
    else:
        out = subprocess.run(["pgrep", "-f", "MeterEMS start.*--child"], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


def cli(*a) -> str:
    r = subprocess.run([exe, *a], capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    print(a, r.returncode, r.stdout, r.stderr)
    if r.returncode:
        sys.exit("指令失敗")
    return r.stdout


try:
    cli("autostart", "on")
    wait(True, 90, "背景已啟動")
    time.sleep(5)
    pids = collectors()
    assert pids, "找不到收集程式"
    for p in pids:
        os.kill(p, signal.SIGTERM if WIN else signal.SIGKILL)
    wait(False, 20, "收集程式被強制結束")
    wait(True, 60, "已自動重新啟動")
    assert "已設定" in cli("autostart", "status")
    got = next((p for _ in range(5) if (p := autostart.folder())), None)         # 更新版本時靠它找到舊資料夾
    assert got and got.samefile(os.path.dirname(exe)), f"讀不出登記的資料夾：{got}"
    print("OK: 讀得出登記的資料夾")
    assert "已經在執行" in cli("start")
finally:
    cli("autostart", "off")
wait(False, 40, "已停止")
end = time.time() + 30
while collectors() and time.time() < end:
    time.sleep(1)
assert not collectors(), "取消後還有收集程式在執行"
