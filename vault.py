"""ワイン台帳(Obsidian保管庫)の読み書きと類似判定。

保管庫は WINE_VAULT_PATH で指定する。未設定・存在しない・書き込み不可のときは
例外を出さず「台帳なし」として扱う(従来動作を壊さない)。
"""
import fcntl
import hashlib
import os
import re
import tempfile
import unicodedata
from contextlib import contextmanager
from typing import Optional

SEP = "｜"
MIN_COLS = 5  # B-roll.md が5列、他は6列
_STOP = {"a", "the", "of", "in", "on", "with", "and"}
APPEND_ONLY = {"B-roll.md", "投稿テーマ.md"}  # ai-org の追記専用。行の書き換えはしない


def vault_path() -> Optional[str]:
    p = os.environ.get("WINE_VAULT_PATH", "").strip()
    return p if p and os.path.isdir(p) else None


def default_vault_path(env_file: Optional[str] = None) -> str:
    """保管庫のパス。環境変数 → リポジトリの .env の WINE_VAULT_PATH → 従来の既定値の順。(スクリプトの単体実行用)"""
    p = os.environ.get("WINE_VAULT_PATH", "").strip()
    if not p:
        env_file = env_file or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
        try:
            with open(env_file, encoding="utf-8") as f:
                for line in f:
                    k, _, v = line.strip().partition("=")
                    if k.strip() == "WINE_VAULT_PATH":
                        p = v.strip().strip('"').strip("'")
        except OSError:
            pass
    return p or os.path.expanduser("~/Documents/ワイン台帳")


def _ledger(vault: str, ledger_file: str) -> str:
    return os.path.join(vault, "01_台帳", ledger_file)


LOCK_DIR = os.path.expanduser("~/Library/Caches/ai-org-wine-vault")  # 起動元(LaunchAgent/端末)で変わらない固定の場所


def _lock_path(path: str) -> str:
    key = unicodedata.normalize("NFC", os.path.realpath(path))
    name = hashlib.sha1(key.encode("utf-8")).hexdigest()
    try:
        os.makedirs(LOCK_DIR, exist_ok=True)
        base = LOCK_DIR
    except OSError:
        base = tempfile.gettempdir()
    return os.path.join(base, f"{name}.lock")


@contextmanager
def file_lock(path: str):
    """path ごとの排他ロック。ロックファイルは保管庫(iCloud同期)の外に置く。"""
    lock_path = _lock_path(path)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # クローズでロックも解放される


def _clean(c) -> str:
    return re.sub(r"[｜\r\n]+", " ", str(c)).strip()


def append_row(vault: Optional[str], ledger_file: str, cols: list) -> bool:
    if not vault:
        return False
    clean = [_clean(c) for c in cols]
    path = _ledger(vault, ledger_file)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with file_lock(path):
            text = SEP.join(clean) + "\n"
            if not os.path.exists(path):
                text = f"# {ledger_file}\n" + text
            with open(path, "a", encoding="utf-8") as f:
                f.write(text)
        return True
    except OSError:
        return False


def update_row_status(vault: Optional[str], ledger_file: str, name: str, location: str, new_status: str) -> bool:
    """名称(列0)と場所(列4)が一致する行の最終列(使用状況)を差し替える。追記専用ファイルは拒否。"""
    if not vault or ledger_file in APPEND_ONLY:
        return False
    path = _ledger(vault, ledger_file)
    try:
        with file_lock(path):
            with open(path, encoding="utf-8") as f:
                lines = f.read().split("\n")
            changed = False
            for i, line in enumerate(lines):
                cols = [c.strip() for c in line.split(SEP)]
                if (not changed and len(cols) >= MIN_COLS and not line.startswith("#")
                        and cols[0] == _clean(name) and cols[4] == _clean(location)):
                    cols[-1] = _clean(new_status)
                    lines[i] = SEP.join(cols)
                    changed = True
            if not changed:
                return False
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            os.replace(tmp, path)
        return True
    except (OSError, UnicodeDecodeError):
        return False


def read_rows(vault: Optional[str], ledger_file: str, limit: int = 10) -> list:
    if not vault:
        return []
    try:
        with open(_ledger(vault, ledger_file), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    rows = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        cols = [c.strip() for c in line.split(SEP)]
        if len(cols) >= MIN_COLS:
            rows.append(cols)
    return rows[-limit:] if limit > 0 else []


def all_rows(vault: Optional[str], ledger_file: str) -> list:
    return read_rows(vault, ledger_file, 10**6)


def slug_words(video_url: str) -> set:
    m = re.search(r"/video/([^/?#]+)", video_url or "")
    if not m:
        return set()
    return {
        w for w in m.group(1).lower().split("-")
        if w and not w.isdigit() and w not in _STOP
    }


def is_similar(words: set, recent: list, threshold: float = 0.5) -> bool:
    if not words:
        return False
    for other in recent:
        if not other:
            continue
        union = words | other
        if union and len(words & other) / len(union) >= threshold:
            return True
    return False


def recent_broll_words(vault: Optional[str], limit: int = 30) -> list:
    return [set(r[2].lower().split()) for r in read_rows(vault, "B-roll.md", limit)]


def ledger_summary(vault: Optional[str], limit: int = 10) -> str:
    rows = read_rows(vault, "投稿テーマ.md", limit)
    return "\n".join(f"・{r[0]}（{r[2]}）" for r in rows)
