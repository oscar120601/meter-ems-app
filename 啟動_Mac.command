#!/bin/bash
# 電表 EMS：Mac 啟動檔（雙擊執行）。有 sites/site.yaml 就正式收集，沒有就進試用模式。
cd "$(dirname "$0")" || exit 1
xattr -dr com.apple.quarantine . 2>/dev/null
PY=""
for c in python3.13 python3.12 python3.11 python3 /Library/Frameworks/Python.framework/Versions/3.1?/bin/python3; do
  if "$c" -c 'import sys; sys.exit(sys.version_info < (3,11))' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "還沒有安裝 Python。即將打開下載頁，安裝完成後再雙擊本檔一次。"
  open "https://www.python.org/downloads/"
  read -r -p "按 Enter 關閉…"; exit 1
fi
if [ ! -f .venv/ready ]; then
  echo "第一次啟動，正在下載需要的元件（要連網路，約 1 分鐘）…"
  if "$PY" -m venv .venv && .venv/bin/python -m pip install -q -r requirements.txt; then
    touch .venv/ready
  else
    echo "元件安裝失敗，請確認網路後再雙擊一次。"
    read -r -p "按 Enter 關閉…"; exit 1
  fi
fi
echo "使用期間請不要關閉這個視窗，關掉就會停止收集。"
.venv/bin/python -m meter_ems start --open
read -r -p "程式已結束，按 Enter 關閉…"
