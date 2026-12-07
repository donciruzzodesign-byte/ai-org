#!/bin/bash
# ダブルクリックすると、AI組織図(稼働状況)がブラウザで開きます。終了はこのウィンドウで Ctrl+C。
cd "$(dirname "$0")" && python3 scripts/org_dashboard.py
