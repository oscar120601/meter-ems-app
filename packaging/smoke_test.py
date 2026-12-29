"""啟動打包好的程式，確認畫面和模擬收集都正常。用法：python packaging/smoke_test.py <網址> [指令…]"""
import json
import subprocess
import sys
import time
import urllib.request

url, cmd = sys.argv[1], sys.argv[2:]
proc = subprocess.Popen(cmd) if cmd else None
try:
    end = time.time() + 120
    while True:
        try:
            comm = json.load(urllib.request.urlopen(url + "/api/comm", timeout=5))
            if all(d["state"] == "ok" for d in comm["devices"]):
                break
        except OSError:
            comm = None
        if time.time() > end or proc and proc.poll() is not None:
            sys.exit(f"啟動失敗：{comm}")
        time.sleep(1)
    o = json.load(urllib.request.urlopen(url + "/api/overview", timeout=10))
    page = urllib.request.urlopen(url + "/", timeout=5).read().decode("utf-8")
    assert o["power_kw"] > 0 and o["devices_ok"] == o["devices_total"] and "能源管理系統" in page
    pdf = urllib.request.urlopen(url + "/api/report/monthly?month=" + json.load(urllib.request.urlopen(url + "/api/monthly", timeout=20))["month"], timeout=60).read()
    assert pdf[:5] == b"%PDF-" and len(pdf) > 20_000, "月報 PDF 產生失敗"
    assert json.load(urllib.request.urlopen(url + "/api/forecast", timeout=60))["ready"], "用電預測失敗"
    print(f"OK: {o['devices_ok']}/{o['devices_total']} devices, {o['power_kw']:.1f} kW")
finally:
    if proc:
        proc.kill()
