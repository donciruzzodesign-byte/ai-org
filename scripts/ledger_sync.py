"""ワイン台帳(Obsidian保管庫)を、制作・投稿の実態に合わせて自動更新する。

- 着手宣言(02_進行中.md)の安全な更新
- 自動で確定できないものを積む追記専用キュー(05_未確認キュー.md)
- 新規フォルダの検知、Instagram投稿の照合、台帳の整合チェック

保管庫がない・書き込めないときは例外を出さず何もしない(週次タスクを止めない)。
"""
import json
import os
import re
import sys
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import vault as vault_mod
from scripts import backfill_wine_vault as backfill

SEP = vault_mod.SEP
PROGRESS_FILE = "02_進行中.md"
QUEUE_FILE = "05_未確認キュー.md"
PROGRESS_HEADER = "# 進行中\n\n着手前にここへ宣言し、完了したら消す。\n\n形式：`誰｜何を｜開始日`\n"
QUEUE_HEADER = "# 未確認キュー\n\n自動で確定できなかったものを積む追記専用の一覧。確定は人かClaudeアプリが行う。\n\n形式：`日時｜種類｜内容｜場所｜理由`\n"


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _c(x) -> str:
    return vault_mod._clean(_nfc(str(x)))


def _read(path: str) -> str:
    """ファイルが無いときだけ ""。読めない(権限・文字コード・iCloud退避)ときは OSError。上書きで中身を消さないため。"""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError as e:
        raise OSError(f"読めないファイル: {path}") from e


def _replace(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def declare_start(vault: Optional[str], who: str, what: str, today: Optional[str] = None) -> bool:
    if not vault or not os.path.isdir(vault):
        return False
    path = os.path.join(vault, PROGRESS_FILE)
    prefix = f"{_c(who)}{SEP}{_c(what)}{SEP}"
    try:
        with vault_mod.file_lock(path):
            text = _read(path) or PROGRESS_HEADER
            if any(l.startswith(prefix) for l in text.splitlines()):
                return False
            if not text.endswith("\n"):
                text += "\n"
            _replace(path, text + prefix + (today or datetime.now().strftime("%Y-%m-%d")) + "\n")
        return True
    except OSError:
        return False


def declare_done(vault: Optional[str], who: str, what: str) -> bool:
    if not vault or not os.path.isdir(vault):
        return False
    path = os.path.join(vault, PROGRESS_FILE)
    prefix = f"{_c(who)}{SEP}{_c(what)}{SEP}"
    try:
        with vault_mod.file_lock(path):
            lines = _read(path).split("\n")
            kept = [l for l in lines if not l.startswith(prefix)]
            if len(kept) == len(lines):
                return False
            _replace(path, "\n".join(kept))
        return True
    except OSError:
        return False


@contextmanager
def work_declared(vault: Optional[str], who: str, what: str):
    """着手時に宣言し、終了時(例外時も)に消す。保管庫まわりの失敗は握りつぶす。"""
    declare_start(vault, who, what)
    try:
        yield
    finally:
        declare_done(vault, who, what)


def queue_add(vault: Optional[str], kind: str, summary: str, location: str, reason: str,
              now: Optional[str] = None) -> bool:
    """未確認キューへ追記する。同じ(種類,場所)は二度積まない。"""
    if not vault or not os.path.isdir(vault):
        return False
    path = os.path.join(vault, QUEUE_FILE)
    kind, location = _c(kind), _c(location)
    try:
        with vault_mod.file_lock(path):
            text = _read(path)
            for line in text.splitlines():
                cols = line.split(SEP)
                if len(cols) >= 5 and not line.startswith("#") and cols[1] == kind and _nfc(cols[3]) == location:
                    return False
            row = SEP.join([_c(now or datetime.now().strftime("%Y-%m-%d %H:%M")), kind, _c(summary), location, _c(reason)])
            if not text:
                text = QUEUE_HEADER
            elif not text.endswith("\n"):
                text += "\n"
            _replace(path, text + row + "\n")
        return True
    except OSError:
        return False


# ---- 新規ファイル・フォルダの検知 ----
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SEEN_FILE = os.path.join(ROOT, "output", ".ledger_sync_seen.json")  # output/ はGit管理外
CLAUDE_OUTPUTS = "Claude outputs"
CONFLICT_RE = re.compile(r" [2-9]$")


def is_conflict_copy(name: str) -> bool:
    stem = os.path.splitext(name)[0]
    return bool(CONFLICT_RE.search(name) or CONFLICT_RE.search(stem)
                or "のコピー" in name or "conflicted copy" in name.lower())


def is_ready(path: str, now: float, quiet_seconds: int = 120) -> bool:
    """iCloud同期の途中(*.icloud が残る・直近に更新あり)でなければ True。"""
    newest = 0.0
    try:
        newest = os.path.getmtime(path)
        if os.path.isdir(path):
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for f in files:
                    if f.endswith(".icloud"):
                        return False
                    if not f.startswith("."):
                        newest = max(newest, os.path.getmtime(os.path.join(root, f)))
    except OSError:
        return False
    return now - newest >= quiet_seconds


def default_roots(vault: Optional[str]) -> list:
    roots = [os.path.join(vault, CLAUDE_OUTPUTS)] if vault else []
    roots.append(backfill.DEFAULT_ARCHIVE)
    return [r for r in roots if os.path.isdir(r)]


def _candidates(root: str) -> list:
    """(台帳キー, 名称, 種類, パス)。Claude outputs は直下の子を全て「未分類」とする。"""
    if os.path.basename(root.rstrip("/")) == CLAUDE_OUTPUTS:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            return []
        return [("未分類", _nfc(n), "要確認", os.path.join(root, n)) for n in names
                if not n.startswith(".") and not backfill._blocked(n)]
    return [(k, n, kind, p) for k, n, kind, p in backfill._plan(root)]


def _registered_paths(vault: str) -> set:
    return {_nfc(r[4]) for f in backfill.LEDGER_OF.values() for r in vault_mod.all_rows(vault, f)}


def _load_seen(path: str) -> dict:
    """{監視先: [既知のパス]}。ファイルが無い・古い形式なら空。"""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return {k: set(v) for k, v in d["roots"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _save_seen(path: str, seen: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _replace(path, json.dumps({"roots": {k: sorted(v) for k, v in seen.items()}}, ensure_ascii=False))


def scan_new(vault: Optional[str], roots: list, seen_path: str, now: Optional[float] = None,
             dry_run: bool = False) -> dict:
    result = {"registered": [], "queued": [], "waiting": [], "baseline": False}
    if not vault or not os.path.isdir(vault):
        return result
    now = time.time() if now is None else now
    seen = _load_seen(seen_path)
    registered = _registered_paths(vault)
    changed = False
    for root in roots:
        if not os.path.isdir(root):
            continue
        cands = _candidates(root)
        if root not in seen:
            if cands:  # 監視先ごとに、読めた最初の回は既知として記録するだけ(台帳を洪水にしない)
                result["baseline"] = True
                seen[root] = {_nfc(c[3]) for c in cands}
                changed = True
            continue  # 読めない・空の監視先は基準を作らない
        for key, name, kind, path in cands:
            npath = _nfc(path)
            if npath in seen[root]:
                continue
            if not is_ready(path, now):
                result["waiting"].append(path)
                continue
            if npath in registered:
                seen[root].add(npath)
                changed = True
                continue
            if is_conflict_copy(name):
                reason = "競合コピーの可能性"
            elif key in backfill.LEDGER_OF and os.path.isdir(path):
                n = backfill._count_files(path)
                if n == 0:  # 空のうちは登録も既知にもせず、中身が入るまで待つ
                    result["waiting"].append(path)
                    continue
                result["registered"].append(path)
                if not dry_run:
                    date = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
                    vault_mod.append_row(vault, backfill.LEDGER_OF[key], [name, kind, f"{n}ファイル", date, npath, "登録済み"])
                    seen[root].add(npath)
                    changed = True
                continue
            else:
                reason = "自動で分類できない新規項目"
            result["queued"].append(path)
            if not dry_run:
                queue_add(vault, "新規", name, npath, reason)
                seen[root].add(npath)
                changed = True
    if changed and not dry_run:
        _save_seen(seen_path, seen)
    return result


# ---- Instagram投稿の照合 ----
PENDING_WORDS = ("未投稿", "制作済み", "叩き台", "キャプション作成済み")
RECONCILE_LEDGERS = ("シリーズ.md", "州別.md", "講座の回.md", "配布物.md")  # 追記専用の2つは対象外
_KIND_WORDS = {"リール", "カルーセル", "資料", "シリーズ", "vs"}
MATCH_MIN, RUNNER_UP_MAX = 0.6, 0.4


def _jst_date(timestamp: str) -> str:
    """Graph APIのタイムスタンプ('2026-11-10T09:00:00+0900')をJSTの YYYY-MM-DD にする。"""
    dt = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S%z")
    return dt.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).lower()


_HASHTAG_RE = re.compile(r"[#＃]\S+")


def _name_tokens(name: str) -> list:
    base = re.sub(r"[(（][^)）]*[)）]", " ", _norm(name))
    toks = re.split(r"[\s・×/＋+\-_,、。:：]+", base)
    return [t for t in toks if len(t) >= 2 and not t.isdigit() and t not in _KIND_WORDS]


def match_post(row: list, media_items: list):
    """確信できる1件なら (media, "")、そうでなければ (None, 理由)。"""
    toks = _name_tokens(row[0])
    if len(toks) < 2:
        return None, "名称から照合に使う語が足りない(2語未満)"
    scored = []
    for m in media_items:
        try:
            if re.match(r"\d{4}-\d{2}-\d{2}$", row[3]) and _jst_date(m["timestamp"]) < row[3]:
                continue
        except (KeyError, ValueError):
            continue
        cap = _HASHTAG_RE.sub(" ", _norm(m.get("caption") or ""))  # ハッシュタグでは照合しない
        ratio = sum(1 for t in toks if t in cap) / len(toks)
        if ratio >= MATCH_MIN:
            scored.append((ratio, m))
    if not scored:
        return None, "該当する投稿が見つからない"
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[1][0] >= RUNNER_UP_MAX:
        return None, "候補が複数"
    return scored[0][1], ""


def reconcile_posts(vault: Optional[str], media_items: list, dry_run: bool = False) -> dict:
    result = {"updated": [], "queued": []}
    if not vault or not media_items:
        return result
    decided = []  # (台帳, 行, 投稿, 理由)
    for ledger in RECONCILE_LEDGERS:
        for row in vault_mod.all_rows(vault, ledger):
            status = row[-1]
            if "投稿済" in status or not any(w in status for w in PENDING_WORDS):
                continue
            media, reason = match_post(row, media_items)
            decided.append([ledger, row, media, reason])
    uses = {}
    for d in decided:
        if d[2]:
            uses[d[2]["permalink"]] = uses.get(d[2]["permalink"], 0) + 1
    for d in decided:  # 同じ投稿が複数の行に当たったときは、どれも確定しない
        if d[2] and uses[d[2]["permalink"]] > 1:
            d[2], d[3] = None, "同じ投稿が複数の行に当たった"
    for ledger, row, media, reason in decided:
        if media:
            result["updated"].append(row[0])
            if not dry_run:
                vault_mod.update_row_status(vault, ledger, row[0], row[4],
                                            f"投稿済み({_jst_date(media['timestamp'])} {media['permalink']})")
        else:
            result["queued"].append(row[0])
            if not dry_run:
                queue_add(vault, "投稿照合", row[0], row[4], reason)
    return result


def fetch_media_for_reconcile(env: Optional[dict] = None, days: int = 60) -> Optional[list]:
    """Metaの認証情報が無い・取得に失敗したときは None(週次タスクを止めない)。"""
    env = os.environ if env is None else env
    token, ig_id = env.get("META_ACCESS_TOKEN"), env.get("META_IG_USER_ID")
    if not token or not ig_id:
        return None
    try:
        import tools_instagram
        since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        return tools_instagram.fetch_recent_media(ig_id, token, since)
    except Exception:
        return None


# ---- 整合チェック ----
INTEGRITY_LEDGERS = RECONCILE_LEDGERS + ("投稿テーマ.md",)  # B-roll は列構成が別


def check_integrity(vault: Optional[str], today: Optional[str] = None, stale_days: int = 14,
                    dry_run: bool = False) -> dict:
    """台帳の場所の実在・保存先未確認・古い使用状況を検査し、見つかったものをキューへ積む。"""
    out = {"missing_path": 0, "unconfirmed_location": 0, "stale_status": 0}
    if not vault:
        return out
    today_d = datetime.strptime(today or datetime.now().strftime("%Y-%m-%d"), "%Y-%m-%d")
    for ledger in INTEGRITY_LEDGERS:
        for row in vault_mod.all_rows(vault, ledger):
            name, date, loc, status = row[0], row[3], row[4], row[-1]
            key = f"台帳:{ledger}/{name}"  # キューの重複排除キー(行ごとに一意)
            if "保存先未確認" in loc:
                out["unconfirmed_location"] += 1
                if not dry_run:
                    queue_add(vault, "整合:保存先未確認", name, key, "保存先が未確認のまま")
            elif loc.startswith("/"):
                try:
                    os.stat(loc)
                except FileNotFoundError:
                    out["missing_path"] += 1
                    if not dry_run:
                        queue_add(vault, "整合:場所なし", name, loc, "場所が存在しない")
                except OSError:
                    pass  # 権限で確かめられない場合は「無い」と判定しない
            if any(w in status for w in PENDING_WORDS) and "投稿済" not in status:
                try:
                    age = (today_d - datetime.strptime(date, "%Y-%m-%d")).days
                except ValueError:
                    continue
                if age >= stale_days:
                    out["stale_status"] += 1
                    if not dry_run:
                        queue_add(vault, "整合:状況古い", name, key, f"使用状況が古い可能性({age}日経過)")
    return out


# ---- ジョブの入口(runner と CLI から呼ぶ) ----
def run_scan(vault: Optional[str], log=print, dry_run: bool = False) -> dict:
    r = scan_new(vault, default_roots(vault), SEEN_FILE, dry_run=dry_run)
    if r["baseline"]:
        log("基準を記録しました(既存の項目は登録しません)")
    for p in r["registered"]:
        log(f"台帳へ登録: {p}")
    for p in r["queued"]:
        log(f"未確認キューへ: {p}")
    for p in r["waiting"]:
        log(f"同期待ち(次回に再判定): {p}")
    return r


def run_reconcile(vault: Optional[str], log=print, dry_run: bool = False) -> dict:
    media = fetch_media_for_reconcile()
    if media is None:
        log("投稿照合: Meta認証情報なし、または取得失敗のためスキップ")
        return {"updated": [], "queued": [], "skipped": True}
    r = reconcile_posts(vault, media, dry_run=dry_run)
    for n in r["updated"]:
        log(f"投稿済みに更新: {n}")
    for n in r["queued"]:
        log(f"照合保留(キューへ): {n}")
    return r


def run_integrity(vault: Optional[str], log=print, dry_run: bool = False) -> dict:
    r = check_integrity(vault, dry_run=dry_run)
    log(f"整合チェック: 場所なし{r['missing_path']}件 / 保存先未確認{r['unconfirmed_location']}件 / 状況古い{r['stale_status']}件")
    return r


def _load_env() -> None:
    env_path = os.path.join(ROOT, ".env")
    if os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main(argv=None, load_env: bool = True) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="ワイン台帳の同期ジョブを手動で実行する")
    ap.add_argument("job", choices=["scan", "reconcile", "integrity"])
    ap.add_argument("--vault", default=None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if load_env:
        _load_env()
    vault = a.vault or vault_mod.vault_path()
    if not vault:
        print("保管庫が見つかりません(WINE_VAULT_PATH を確認してください)")
        return 1
    {"scan": run_scan, "reconcile": run_reconcile, "integrity": run_integrity}[a.job](vault, dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
