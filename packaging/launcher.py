"""免安裝版（Windows、Mac）的進入點（PyInstaller 用）。"""
import sys

from meter_ems.__main__ import main

sys.exit(main())
