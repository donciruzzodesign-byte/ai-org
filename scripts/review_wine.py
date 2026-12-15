"""ワイン週次の生成物を自動確認し、明らかな誤りだけ直して報告する（試作）。

- 対象: Notion「コンテンツ生成物」DBの、今週作成・カテゴリ=ワイン・ステータス≠完成のページ
- 明らかな誤り(綴り・産地/品種/等級の取り違え等)だけ自動訂正。判断が分かれる所は直さず「要相談」で報告
- `完成` は付けない(オーナーが手動)。訂正前の本文は logs/review/ にバックアップ
- 既定は dry-run（何も書かない）。`--apply` でNotionを書き換え、報告ページも作る

使い方: python3 scripts/review_wine.py [--apply] [--page PAGE_ID]
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import tools  # noqa: E402
from runner import MODEL, client, save_log  # noqa: E402  (import時に .env を読む)

REPORT_PREFIX = "確認レポート"
CHECK_TOOLS = {"web_search", "fetch_page"}
SYSTEM = """あなたはイタリアワインの事実確認担当です。ソムリエ協会の試験範囲(産地・品種・DOCG/DOC/IGT・法規・年代)と、
CUBOCCI STUDIOの方針に沿って、渡された制作物を校閲します。必要なら web_search / fetch_page で裏取りしてください。

出力は最後に必ず次のJSONだけを ```json で返す:
{"fixes":[{"old":"原文の一部(そのまま・短く・ページ内で一意)","new":"訂正後","reason":"根拠"}],
 "consult":[{"quote":"該当箇所","issue":"気になる点","why":"自動で直さない理由"}]}

ルール:
- fixes は「明らかな誤り」だけ: 綴り/表記ゆれ、産地・品種・等級・年代・数字の明確な取り違え。根拠が確かな時のみ。
- 好み・言い回し・構成・解釈が分かれる点・裏取りできない点は fixes に入れず consult に入れる。
- old は原文に一字一句ある文字列。改行をまたがない。迷ったら consult。
- 誤りが無ければ両方とも空配列。"""


def _headers():
    return tools._notion_headers(os.environ["NOTION_API_KEY"])


def list_pages(since_iso: str) -> list:
    body = {"filter": {"and": [
        {"property": "カテゴリ", "select": {"equals": "ワイン"}},
        {"property": "ステータス", "select": {"does_not_equal": "完成"}},
        {"timestamp": "created_time", "created_time": {"on_or_after": since_iso}},
    ]}}
    r = requests.post(f"https://api.notion.com/v1/databases/{os.environ['NOTION_DATABASE_ID']}/query",
                      headers=_headers(), json=body, timeout=20)
    r.raise_for_status()
    pages = [(p["id"], tools._extract_title(p.get("properties", {}))) for p in r.json()["results"]]
    return [(i, t) for i, t in pages if not t.startswith(REPORT_PREFIX)]


def read_blocks(page_id: str) -> list:
    blocks, cursor = [], None
    while True:
        url = f"https://api.notion.com/v1/blocks/{page_id}/children?page_size=100"
        if cursor:
            url += f"&start_cursor={cursor}"
        r = requests.get(url, headers=_headers(), timeout=20)
        r.raise_for_status()
        data = r.json()
        blocks += data["results"]
        if not data.get("has_more"):
            return blocks
        cursor = data["next_cursor"]


def _items(block: dict) -> list:
    payload = block.get(block.get("type", ""), {})
    return payload.get("rich_text", []) if isinstance(payload, dict) else []


def review(title: str, text: str) -> dict:
    messages = [{"role": "user", "content": f"# {title}\n\n{text}"}]
    defs = [t for t in tools.TOOL_DEFINITIONS if t["name"] in CHECK_TOOLS]
    for _ in range(12):  # 調べ物の往復の上限
        with client.messages.stream(model=MODEL, max_tokens=16000, system=SYSTEM,
                                    tools=defs, messages=messages) as s:
            resp = s.get_final_message()
        if resp.stop_reason != "tool_use":
            break
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for b in resp.content:
            if b.type == "tool_use":
                try:
                    out = tools.execute_tool(b.name, b.input)
                except Exception as e:
                    out = f"ツール実行エラー: {e}"
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
        messages.append({"role": "user", "content": results})
    out = "".join(b.text for b in resp.content if hasattr(b, "text"))
    m = re.search(r"```json\s*(\{.*\})\s*```", out, re.S)
    if not m:
        return {"fixes": [], "consult": [{"quote": "(全体)", "issue": "確認結果を読み取れませんでした",
                                          "why": "出力形式エラー。手動確認してください"}]}
    return json.loads(m.group(1))


def plan_fixes(blocks: list, fixes: list) -> tuple:
    """fixes を (適用予定, 要相談へ回すもの) に分ける。本文中で1か所だけ・1つの書式区間に収まるものだけ適用。"""
    apply_, skipped = [], []
    for f in fixes:
        old, new = f.get("old", ""), f.get("new", "")
        hits = [(b, i) for b in blocks for i, it in enumerate(_items(b))
                if old and old in it.get("plain_text", "")]
        total = sum(it.get("plain_text", "").count(old) for b in blocks for it in _items(b))
        page_text = "\n".join("".join(it.get("plain_text", "") for it in _items(b)) for b in blocks)
        if old and new and old != new and len(hits) == 1 and total == 1 and page_text.count(old) == 1:
            apply_.append((hits[0][0], hits[0][1], f))
        else:
            skipped.append({"quote": old, "issue": f"「{new}」への訂正案: {f.get('reason', '')}",
                            "why": "原文の位置を一意に特定できない/書式をまたぐため自動で直さない"})
    return apply_, skipped


def _clean(it: dict, content: str) -> dict:
    text = {"content": content}
    if it.get("text", {}).get("link"):
        text["link"] = it["text"]["link"]
    return {"type": "text", "text": text, "annotations": it.get("annotations", {})}


def apply_fix(block: dict, idx: int, fix: dict):
    items = _items(block)
    rich = [_clean(it, it["plain_text"].replace(fix["old"], fix["new"]) if i == idx else it["plain_text"])
            for i, it in enumerate(items)]
    r = requests.patch(f"https://api.notion.com/v1/blocks/{block['id']}", headers=_headers(),
                       json={block["type"]: {"rich_text": rich}}, timeout=20)
    r.raise_for_status()


def run(apply: bool, only_page: str = "") -> str:
    now = datetime.now()
    since = (now.replace(hour=0, minute=0, second=0, microsecond=0)
             - timedelta(days=now.weekday())).isoformat()
    pages = [(only_page, only_page)] if only_page else list_pages(since)
    lines = [f"# ワイン週次 確認レポート {now:%Y-%m-%d}", f"モード: {'自動訂正あり' if apply else '試し読み(書き換えなし)'}", ""]
    if not pages:
        lines.append("今週の未完成ワインページはありません。")
    for pid, title in pages:
        blocks = read_blocks(pid)
        text = "\n".join("".join(it.get("plain_text", "") for it in _items(b)) for b in blocks)
        result = review(title, text)
        todo, skipped = plan_fixes(blocks, result.get("fixes", []))
        consult = result.get("consult", []) + skipped
        lines.append(f"## {title}")
        if todo and apply:
            bdir = os.path.join(ROOT, "logs", "review", now.strftime("%Y-%m-%d"))
            os.makedirs(bdir, exist_ok=True)
            with open(os.path.join(bdir, f"{pid}.txt"), "w", encoding="utf-8") as f:
                f.write(text)  # 訂正前の本文
            for block, idx, fix in todo:
                apply_fix(block, idx, fix)
        lines.append(f"### 訂正{'した' if apply else '予定(未適用)'}（{len(todo)}件）")
        lines += [f"- 「{f['old']}」→「{f['new']}」 根拠: {f.get('reason', '')}" for _, _, f in todo] or ["- なし"]
        lines.append(f"### 要相談（{len(consult)}件・自動では直していません）")
        lines += [f"- 「{c.get('quote', '')}」 {c.get('issue', '')}（{c.get('why', '')}）" for c in consult] or ["- なし"]
        lines.append("")
    report = "\n".join(lines)
    save_log(report, "ワイン週次 自動確認")
    if apply:
        print(tools.save_to_notion(f"{REPORT_PREFIX}（ワイン） ({now:%Y-%m-%d})", report, status="要確認"))
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--page", default="")
    a = ap.parse_args()
    print(run(a.apply, a.page))
