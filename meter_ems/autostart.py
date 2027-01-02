"""開機自動啟動。Windows 用工作排程器（不必登入），Mac 用登入後的背景服務。容器版由 Docker 負責。"""
from __future__ import annotations

import getpass
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape, unescape

TASK = "MeterEMS"
LABEL = "local.meter-ems"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _run(*cmd) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace")


def task_xml(cmd: list[str], folder: Path, user: str) -> str:
    """不限執行時間（預設三天就會被停掉）、用電池也照跑、失敗每分鐘重試。"""
    args = " ".join(f'"{a}"' if " " in a else a for a in cmd[1:])
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>電表 EMS：開機自動收集</Description></RegistrationInfo>
  <Triggers><BootTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></BootTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>S4U</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate><StartWhenAvailable>true</StartWhenAvailable><AllowStartOnDemand>true</AllowStartOnDemand><Enabled>true</Enabled><ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure></Settings>
  <Actions Context="Author"><Exec><Command>{escape(cmd[0])}</Command><Arguments>{escape(args)}</Arguments><WorkingDirectory>{escape(str(folder))}</WorkingDirectory></Exec></Actions>
</Task>"""


def plist(cmd: list[str], folder: Path) -> dict:
    return {"Label": LABEL, "ProgramArguments": ["/usr/bin/caffeinate", "-i", *cmd], "WorkingDirectory": str(folder), "RunAtLoad": True,
            "KeepAlive": True, "ThrottleInterval": 30, "EnvironmentVariables": {"METER_EMS_QUIET": "1"},
            "StandardOutPath": str(folder / "data/start.log"), "StandardErrorPath": str(folder / "data/start.log")}


def on(cmd: list[str], folder: Path) -> str:
    if sys.platform == "win32":
        user = f"{os.environ.get('USERDOMAIN', '')}\\{getpass.getuser()}".lstrip("\\")
        fd, f = tempfile.mkstemp(suffix=".xml")
        os.close(fd)
        try:
            Path(f).write_text(task_xml(cmd, folder, user), encoding="utf-16")
            r = _run("schtasks", "/Create", "/TN", TASK, "/XML", f, "/F")
        finally:
            os.unlink(f)
        if r.returncode:
            raise ValueError(f"沒有設定成功：{(r.stderr or r.stdout).strip()}\n請用「以系統管理員身分執行」開啟命令提示字元，再執行一次")
        _run("schtasks", "/Run", "/TN", TASK)
        return "已設定：這台電腦開機後會在背景自動收集，不必登入，現在也已經啟動。備份到 NAS 時，背景執行可能沒有權限，請到「告警與備份」頁確認備份成功。"
    if sys.platform == "darwin":
        if any(p in folder.parts for p in ("Desktop", "Documents", "Downloads")):
            raise ValueError("macOS 不讓背景程式讀寫桌面、文件和下載項目。請把整個資料夾搬到個人資料夾底下（例如 ~/MeterEMS）再執行一次")
        (folder / "data").mkdir(exist_ok=True)
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        PLIST.write_bytes(plistlib.dumps(plist(cmd, folder)))
        me = f"gui/{os.getuid()}"
        _run("launchctl", "bootout", f"{me}/{LABEL}")
        r = _run("launchctl", "bootstrap", me, str(PLIST))
        if r.returncode:
            raise ValueError(f"沒有設定成功：{(r.stderr or r.stdout).strip()}")
        return "已設定：登入這台 Mac 後會在背景自動收集，現在也已經啟動。要停電後自動恢復，請在系統設定開啟「斷電後自動啟動」和自動登入。"
    raise ValueError("這個系統請改用容器版，compose.yaml 已設定自動重新啟動")


def off() -> str:
    if sys.platform == "win32":
        _run("schtasks", "/End", "/TN", TASK)
        r = _run("schtasks", "/Delete", "/TN", TASK, "/F")
        if r.returncode:
            raise ValueError(f"沒有取消成功：{(r.stderr or r.stdout).strip()}")
    elif sys.platform == "darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        PLIST.unlink(missing_ok=True)
    else:
        raise ValueError("這個系統沒有設定過自動啟動")
    return "已取消自動啟動，背景的收集也停止了。"


def task_folder(out: bytes) -> str:
    """從 schtasks 印出的內容找資料夾。它寫著 UTF-16，實際上常用主控台的編碼，所以一種一種試。"""
    for enc in ("utf-16",) if out[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8", "oem", "mbcs"):
        try:
            m = re.search(r"<WorkingDirectory>(.*?)</WorkingDirectory>", out.decode(enc), re.S)
        except (UnicodeError, LookupError):             # 後兩種只有 Windows 有
            continue
        return unescape(m[1]).strip() if m else ""
    return ""


def folder() -> Path | None:
    """開機自動啟動登記在哪個資料夾。只讀；沒有設定或讀不懂就當作沒有。"""
    try:
        if sys.platform == "win32":
            r = subprocess.run(["schtasks", "/Query", "/TN", TASK, "/XML"], capture_output=True, timeout=2)
            p = task_folder(r.stdout) if r.returncode == 0 else ""
        elif sys.platform == "darwin":
            p = plistlib.loads(PLIST.read_bytes()).get("WorkingDirectory")
        else:
            p = ""
        return Path(p) if isinstance(p, str) and p and "\0" not in p and Path(p).is_absolute() else None
    except Exception:                                   # 內容壞掉時，plistlib 丟出的錯誤種類很多
        return None


def status() -> str:
    if sys.platform == "win32":
        ok = _run("schtasks", "/Query", "/TN", TASK).returncode == 0
    elif sys.platform == "darwin":
        ok = _run("launchctl", "print", f"gui/{os.getuid()}/{LABEL}").returncode == 0
    else:
        ok = False
    return "已設定自動啟動" if ok else "沒有設定自動啟動"
