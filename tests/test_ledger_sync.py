import multiprocessing
import unicodedata

import pytest

import vault
from scripts import ledger_sync as ls


def _lines(tmp_path, name):
    return (tmp_path / name).read_text(encoding="utf-8").splitlines()


def _declared(tmp_path):
    return [l for l in _lines(tmp_path, "02_進行中.md") if l.count("｜") == 2 and not l.startswith("形式")]


def test_declare_start_then_done_roundtrip(tmp_path):
    v = str(tmp_path)
    assert ls.declare_start(v, "ai-org", "月曜テーマ決定", today="2026-11-21") is True
    assert _declared(tmp_path) == ["ai-org｜月曜テーマ決定｜2026-11-21"]
    assert ls.declare_done(v, "ai-org", "月曜テーマ決定") is True
    assert _declared(tmp_path) == []
    assert _lines(tmp_path, "02_進行中.md")[0] == "# 進行中"


def test_declare_start_is_idempotent_for_same_who_what(tmp_path):
    v = str(tmp_path)
    ls.declare_start(v, "ai-org", "X", today="2026-11-21")
    assert ls.declare_start(v, "ai-org", "X", today="2026-11-21") is False
    assert len(_declared(tmp_path)) == 1


def _declare_many(path, who):
    for i in range(20):
        ls.declare_start(path, who, f"task{i}", today="2026-11-21")
    for i in range(20):
        ls.declare_done(path, who, f"task{i}")


def test_two_processes_declare_concurrently_without_corruption(tmp_path):
    ps = [multiprocessing.Process(target=_declare_many, args=(str(tmp_path), w)) for w in ("a", "b")]
    [p.start() for p in ps]
    [p.join() for p in ps]
    assert _declared(tmp_path) == []
    assert _lines(tmp_path, "02_進行中.md")[0] == "# 進行中"


def test_work_declared_removes_line_even_on_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with ls.work_declared(str(tmp_path), "ai-org", "boom"):
            assert len(_declared(tmp_path)) == 1
            raise RuntimeError("x")
    assert _declared(tmp_path) == []


def test_work_declared_with_no_vault_does_not_raise():
    with ls.work_declared(None, "ai-org", "x"):
        pass
    with ls.work_declared("/nonexistent/vault/path", "ai-org", "x"):
        pass


def test_queue_add_dedupes_by_kind_and_location(tmp_path):
    v = str(tmp_path)
    loc = unicodedata.normalize("NFC", "/p/ワイン/ばば")
    assert ls.queue_add(v, "新規", "S", loc, "r", now="2026-11-21 10:00") is True
    assert ls.queue_add(v, "新規", "S", loc, "r", now="2026-11-21 10:03") is False
    assert ls.queue_add(v, "新規", "S", unicodedata.normalize("NFD", loc), "r") is False
    assert ls.queue_add(v, "整合チェック", "S", loc, "r") is True
    rows = [l for l in _lines(tmp_path, "05_未確認キュー.md") if l.count("｜") == 4 and not l.startswith("形式")]
    assert len(rows) == 2 and rows[0].startswith("2026-11-21 10:00｜新規｜S｜")


def test_queue_add_is_append_only(tmp_path):
    v = str(tmp_path)
    ls.queue_add(v, "新規", "S1", "/a", "r", now="t1")
    before = _lines(tmp_path, "05_未確認キュー.md")
    ls.queue_add(v, "新規", "S2", "/b", "r", now="t2")
    assert _lines(tmp_path, "05_未確認キュー.md")[:len(before)] == before


def test_no_vault_returns_false():
    assert ls.queue_add(None, "k", "s", "/a", "r") is False
    assert ls.declare_start(None, "a", "b") is False
    assert ls.declare_done(None, "a", "b") is False
