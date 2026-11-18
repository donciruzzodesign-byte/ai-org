#!/bin/bash
# ダブルクリックすると、DAY2ページの編集画面がブラウザで開きます。終了はこのウィンドウで Ctrl+C。
cd "$(dirname "$0")" && python3 scripts/page_editor.py --dir docs/day2 --port 8767
