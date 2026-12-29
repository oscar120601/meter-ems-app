#!/bin/bash
# 電表 EMS：Mac 免安裝版啟動檔（雙擊執行）。有 sites/site.yaml 就正式收集，沒有就進試用模式。
cd "$(dirname "$0")" || exit 1
# 下載的檔案會逐一被 macOS 擋下來；使用者已放行這個啟動檔，就一起解除同資料夾的檔案
xattr -dr com.apple.quarantine . 2>/dev/null
echo "使用期間請不要關閉這個視窗，關掉就會停止收集。"
# 收集期間不讓 Mac 閒置睡眠（闔上螢幕仍會睡眠）
caffeinate -i ./MeterEMS start --open
read -r -p "程式已結束，按 Enter 關閉…"
