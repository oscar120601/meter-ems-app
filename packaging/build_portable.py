"""打包成免安裝資料夾 dist/MeterEMS 與 zip。在哪個系統執行就產生哪個系統的版本：python packaging/build_portable.py"""
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from meter_ems import __version__  # noqa: E402

PyInstaller.__main__.run([
    str(ROOT / "packaging" / "launcher.py"), "--name", "MeterEMS", "--onedir", "--console", "--noconfirm", "--clean",
    "--paths", str(ROOT), "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build"),
    "--add-data", f"{ROOT / 'meter_ems' / 'templates'}{os.pathsep}meter_ems/templates",
    "--add-data", f"{ROOT / 'meter_ems' / 'web'}{os.pathsep}meter_ems/web",
    "--add-data", f"{ROOT / 'meter_ems' / 'fonts'}{os.pathsep}meter_ems/fonts",
    "--collect-submodules", "reportlab.pdfbase", "--collect-submodules", "uvicorn", "--collect-submodules", "bacpypes3",
    "--collect-submodules", "asyncua", "--collect-submodules", "pytds", "--collect-submodules", "pg8000", "--collect-submodules", "pymysql",
])
out = ROOT / "dist" / "MeterEMS"
(out / "sites" / "templates").mkdir(parents=True, exist_ok=True)
shutil.copy(ROOT / "sites" / "demo.yaml", out / "sites")
shutil.copy(ROOT / "sites" / "templates" / "demo_ahu.yaml", out / "sites" / "templates")
for f in ("uPlot.LICENSE", "echarts.LICENSE", "echarts.NOTICE", "gridstack.LICENSE"):
    shutil.copy(ROOT / "meter_ems" / "web" / "vendor" / f, out)
shutil.copy(ROOT / "meter_ems" / "fonts" / "NotoSansTC.LICENSE", out)
name = str(ROOT / "dist" / f"MeterEMS-{__version__}")
if sys.platform == "darwin":
    shutil.copy(ROOT / "packaging" / "使用說明_Mac.txt", out / "使用說明.txt")
    start = out / "啟動.command"
    shutil.copy(ROOT / "packaging" / "啟動_Mac免安裝.command", start)
    start.chmod(0o755)
    chip = "apple-silicon" if platform.machine() == "arm64" else "intel"
    # ditto 會保留執行權限和資料夾裡的連結，make_archive 不會
    subprocess.run(["ditto", "-c", "-k", "--norsrc", "--keepParent", str(out), f"{name}-mac-{chip}.zip"], check=True)
else:
    shutil.copy(ROOT / "packaging" / "使用說明.txt", out)
    shutil.make_archive(f"{name}-windows", "zip", ROOT / "dist", "MeterEMS")
