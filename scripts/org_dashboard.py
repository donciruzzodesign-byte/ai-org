"""AI組織の組織図(稼働状況つき)を、このMacだけで開く画面。

使い方: python3 scripts/org_dashboard.py [--port 8780]  (「組織図を開く.command」のダブルクリックでも可)
読むだけで、何も書き換えない。127.0.0.1 のみで待ち受ける。
"""
import argparse
import glob
import json
import os
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from scripts import org_status  # noqa: E402

HTML = os.path.join(ROOT, "scripts", "org_dashboard.html")
HEADER = re.compile(r"^=== (.+) \((\d\d:\d\d)\) ===$")

# runner.py のジョブ関数名 → (担当, 表示名)
JOBS = {
    "monday_task": ("sommelier", "今週テーマ決定"),
    "regional_wines_task": ("sommelier", "州別おすすめワイン"),
    "tuesday_task": ("creator", "動画台本"),
    "tuesday_note_task": ("creator", "note記事"),
    "coffee_tuesday_task": ("creator", "コーヒー台本"),
    "coffee_tuesday_note_task": ("creator", "コーヒーnote記事"),
    "friday_task": ("marketer", "SNS投稿文"),
    "sunday_task": ("marketer", "反応分析"),
    "coffee_friday_task": ("marketer", "コーヒーSNS投稿文"),
    "coffee_monday_task": ("barista", "コーヒーテーマ"),
    "coffee_regional_task": ("barista", "地域別コーヒー"),
    "tuesday_express_task": ("express", "Express素材"),
    "coffee_tuesday_express_task": ("express", "コーヒーExpress素材"),
    "tuesday_video_task": ("video", "ワイン動画素材"),
    "coffee_tuesday_video_task": ("video", "コーヒー動画素材"),
    "ledger_scan_task": ("ledger", "新規ファイル検知"),
    "ledger_reconcile_task": ("ledger", "投稿状況の照合"),
    "ledger_integrity_task": ("ledger", "整合チェック"),
    "instagram_insights_task": ("sync", "Instagram Insights同期"),
    "notion_import_task": ("sync", "Notion→Obsidian"),
    "review_wine_task": ("sommelier", "ワイン自動確認"),
    "wednesday_task": ("sync", "レビュー通知"),
}

# ログの見出し → 担当。上から順に最初に当たったもの
LABELS = [
    ("台帳", "ledger"), ("Express", "express"), ("video-", "video"), ("動画素材", "video"),
    ("Notion→", "sync"), ("Instagram Insights", "sync"), ("レビュー通知", "sync"),
    ("台本", "creator"), ("note記事", "creator"), ("クリエイター", "creator"),
    ("SNS", "marketer"), ("反応分析", "marketer"),
    ("コーヒーテーマ", "barista"), ("地域別コーヒー", "barista"),
    ("今週テーマ", "sommelier"), ("州別", "sommelier"), ("ソムリエ", "sommelier"),
]


def agent_for(label: str) -> str:
    return next((agent for word, agent in LABELS if word in label), "")


def log_history(log_root: str, files: int = 30) -> dict:
    """過去ログの見出しから、担当ごとの直近の記録を新しい順で返す。"""
    history = {}
    paths = sorted(glob.glob(os.path.join(log_root, "????-??", "????-??-??.txt")), key=os.path.basename)
    for path in reversed(paths[-files:]):
        date = os.path.basename(path)[:-4]
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        for i in range(len(lines) - 1, -1, -1):
            m = HEADER.match(lines[i])
            agent = m and agent_for(m.group(1))
            if agent and len(history.setdefault(agent, [])) < 8:
                history[agent].append({
                    "at": f"{date} {m.group(2)}", "label": m.group(1),
                    "failed": lines[i + 1:i + 2] == ["[失敗]"],
                })
    return history


def warnings_tail(path: str, count: int = 6) -> list:
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 100_000))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [l.strip() for l in lines if "❌" in l or "⚠️" in l][-count:][::-1]


def alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def snapshot() -> dict:
    data = org_status.read()
    history = log_history(os.path.join(ROOT, "logs"))
    schedule = sorted(data.get("schedule", []), key=lambda j: j["next"])
    jobs = [{"agent": JOBS[j["job"]][0], "name": JOBS[j["job"]][1], "next": j["next"]}
            for j in schedule if j["job"] in JOBS]
    agents = data.get("agents", {})
    for record in agents.values():
        record["running"] = "ended" not in record and alive(record.get("pid"))
    return {
        "runner_alive": alive(data.get("runner_pid")),
        "agents": agents,
        "jobs": jobs,
        "history": history,
        "warnings": warnings_tail(os.path.join(ROOT, "logs", "launchagent.log")),
    }


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # 外部サイトがDNSを偽装して中身を読むのを防ぐ
        if self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            return self.send_error(403)
        if self.path == "/status":
            body, kind = json.dumps(snapshot(), ensure_ascii=False).encode(), "application/json"
        elif self.path == "/":
            with open(HTML, "rb") as f:
                body, kind = f.read(), "text/html"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    port = args.port
    url = f"http://127.0.0.1:{port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        print(f"すでに起動しています: {url}")
        if not args.no_open:
            webbrowser.open(url)
        return
    print(f"組織図: {url}  (終了は Ctrl+C)")
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
