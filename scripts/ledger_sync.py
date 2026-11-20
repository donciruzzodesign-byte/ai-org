"""ワイン台帳(Obsidian保管庫)を、制作・投稿の実態に合わせて自動更新する。

- 着手宣言(02_進行中.md)の安全な更新
- 自動で確定できないものを積む追記専用キュー(05_未確認キュー.md)
- 新規フォルダの検知、Instagram投稿の照合、台帳の整合チェック

保管庫がない・書き込めないときは例外を出さず何もしない(週次タスクを止めない)。
"""
import os
import sys
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import vault as vault_mod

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
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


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
