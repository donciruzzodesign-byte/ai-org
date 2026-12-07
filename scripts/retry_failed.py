"""直近の失敗タスクを、1回だけやり直す対象を選ぶ(runnerが起動時とスリープ復帰時に呼ぶ)。"""
import glob
import json
import os
import re
from datetime import datetime, timedelta

HEADER = re.compile(r"^=== (.+) \((\d\d:\d\d)\) ===$")

# 失敗ログのラベル → runner のタスク関数名。動画・コーヒー(停止中)と台帳(定期実行)は対象外
TASKS = {
    "月曜：今週テーマ決定": "monday_task",
    "月曜：州別おすすめワイン紹介": "regional_wines_task",
    "火曜：動画台本作成": "tuesday_task",
    "火曜：Express素材生成": "tuesday_express_task",
    "火曜：note記事作成（ワイン）": "tuesday_note_task",
    "金曜：SNS投稿文＋商品リスト": "friday_task",
    "日曜：反応分析レポート": "sunday_task",
    "Instagram Insights同期": "instagram_insights_task",
    "Notion→Obsidian取り込み": "notion_import_task",
}


def latest_records(log_root: str, today: datetime, days: int = 7) -> dict:
    """対象ラベルごとの最新の記録 {ラベル: (日付, 時刻, 失敗か)}。"""
    since = (today - timedelta(days=days)).strftime("%Y-%m-%d")
    latest = {}
    for path in sorted(glob.glob(os.path.join(log_root, "????-??", "????-??-??.txt")), key=os.path.basename):
        date = os.path.basename(path)[:-4]
        if date < since:
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        for i, line in enumerate(lines):
            m = HEADER.match(line)
            label = m and next((t for t in TASKS if m.group(1).startswith(t)), None)
            if label:
                latest[label] = (date, m.group(2), lines[i + 1:i + 2] == ["[失敗]"])
    return latest


def pending(log_root: str, state_path: str, today: datetime) -> list:
    """まだやり直していない失敗を [(ラベル, 関数名, 失敗日, キー)] で返す。古い順。"""
    done = _load(state_path)
    found = []
    for label, (date, hhmm, failed) in latest_records(log_root, today).items():
        key = f"{label}|{date} {hhmm}"
        if failed and key not in done:
            found.append((date, hhmm, label, key))
    return [(label, TASKS[label], date, key) for date, hhmm, label, key in sorted(found)]


def mark(state_path: str, key: str) -> None:
    done = _load(state_path)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump((done + [key])[-200:], f, ensure_ascii=False)


def _load(state_path: str) -> list:
    try:
        with open(state_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []
