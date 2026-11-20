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


# ---- Task 3: 新規検知 ----
import os
import time


def _mk(p, name="a.png", age=1000):
    p.mkdir(parents=True, exist_ok=True)
    f = p / name
    f.write_text("x")
    old = time.time() - age
    for x in (f, p):
        os.utime(x, (old, old))
    return p


@pytest.fixture
def env(tmp_path):
    v = tmp_path / "vault"
    (v / "Claude outputs").mkdir(parents=True)
    a = tmp_path / "archive"
    _mk(a / "リール素材" / "既存シリーズ")
    _mk(a / "1・入門")
    _mk(v / "Claude outputs" / "既存フォルダ")
    return {"v": str(v), "co": str(v / "Claude outputs"), "a": a, "roots": [str(v / "Claude outputs"), str(a)],
            "seen": str(tmp_path / "seen.json")}


def _scan(env, **kw):
    return ls.scan_new(env["v"], env["roots"], env["seen"], **kw)


def test_first_scan_only_records_baseline_and_writes_nothing(env, tmp_path):
    r = _scan(env)
    assert r["baseline"] is True and r["registered"] == [] and r["queued"] == []
    assert vault.all_rows(env["v"], "シリーズ.md") == []
    assert not (tmp_path / "vault" / "05_未確認キュー.md").exists()
    assert os.path.exists(env["seen"])


def test_new_series_folder_is_registered_after_baseline(env):
    _scan(env)
    _mk(env["a"] / "リール素材" / "新シリーズ", "b.mp4")
    r = _scan(env)
    rows = vault.all_rows(env["v"], "シリーズ.md")
    assert len(rows) == 1 and rows[0][0] == "新シリーズ" and rows[0][4] == str(env["a"] / "リール素材" / "新シリーズ")
    assert rows[0][5] == "登録済み" and len(r["registered"]) == 1


def test_new_folder_under_claude_outputs_is_queued_not_ledgered(env, tmp_path):
    _scan(env)
    _mk(tmp_path / "vault" / "Claude outputs" / "bollicine")
    r = _scan(env)
    assert len(r["queued"]) == 1 and vault.all_rows(env["v"], "シリーズ.md") == []
    assert "bollicine" in (tmp_path / "vault" / "05_未確認キュー.md").read_text(encoding="utf-8")


def test_recent_or_icloud_placeholder_folder_waits_then_is_processed(env):
    _scan(env)
    _mk(env["a"] / "リール素材" / "新A", age=5)
    _mk(env["a"] / "リール素材" / "新B", "x.icloud", age=1000)
    r = _scan(env)
    assert len(r["waiting"]) == 2 and vault.all_rows(env["v"], "シリーズ.md") == []
    old = time.time() - 1000
    p = env["a"] / "リール素材" / "新A"
    for x in (p, p / "a.png"):
        os.utime(x, (old, old))
    (env["a"] / "リール素材" / "新B" / "x.icloud").unlink()
    (env["a"] / "リール素材" / "新B" / "x.png").write_text("y")
    os.utime(env["a"] / "リール素材" / "新B" / "x.png", (old, old))
    os.utime(env["a"] / "リール素材" / "新B", (old, old))  # 差し替えで新しくなったフォルダ時刻を戻す
    r = _scan(env)
    assert {x[0] for x in vault.all_rows(env["v"], "シリーズ.md")} == {"新A", "新B"}


def test_conflict_copy_goes_to_queue(env, tmp_path):
    _scan(env)
    (tmp_path / "vault" / "Claude outputs" / "memo 2.md").write_text("x")
    old = time.time() - 1000
    os.utime(tmp_path / "vault" / "Claude outputs" / "memo 2.md", (old, old))
    os.utime(tmp_path / "vault" / "Claude outputs", (old, old))
    r = _scan(env)
    assert len(r["queued"]) == 1
    assert "競合コピー" in (tmp_path / "vault" / "05_未確認キュー.md").read_text(encoding="utf-8")


def test_repeated_scan_does_not_requeue_same_item(env, tmp_path):
    _scan(env)
    _mk(tmp_path / "vault" / "Claude outputs" / "新")
    for _ in range(3):
        _scan(env)
    q = (tmp_path / "vault" / "05_未確認キュー.md").read_text(encoding="utf-8")
    assert q.count("新") == 1 or len([l for l in q.splitlines() if "｜新規｜" in l]) == 1


def test_nfd_path_already_registered_is_not_duplicated(env):
    _scan(env)
    p = _mk(env["a"] / "リール素材" / "ばば", "b.mp4")
    vault.append_row(env["v"], "シリーズ.md", ["ばば", "リール", "1", "2026-11-01",
                                                 unicodedata.normalize("NFD", str(p)), "登録済み"])
    _scan(env)
    assert len(vault.all_rows(env["v"], "シリーズ.md")) == 1


def test_chiave_and_dotfiles_are_ignored(env, tmp_path):
    _scan(env)
    _mk(tmp_path / "vault" / "Claude outputs" / "CHIAVE")
    _mk(tmp_path / "vault" / "Claude outputs" / ".hidden")
    r = _scan(env)
    assert r["queued"] == [] and r["registered"] == []


def test_dry_run_writes_nothing(env, tmp_path):
    _scan(env)
    seen_before = open(env["seen"], encoding="utf-8").read()
    _mk(env["a"] / "リール素材" / "新")
    r = _scan(env, dry_run=True)
    assert len(r["registered"]) == 1
    assert vault.all_rows(env["v"], "シリーズ.md") == []
    assert open(env["seen"], encoding="utf-8").read() == seen_before


def test_scan_with_missing_vault_or_roots_returns_empty_without_raising(tmp_path):
    r = ls.scan_new(None, ["/nope"], str(tmp_path / "s.json"))
    assert r["registered"] == [] and r["queued"] == []
    r = ls.scan_new(str(tmp_path), ["/nope"], str(tmp_path / "s.json"))
    assert r["queued"] == []


# ---- Task 4: 投稿照合 ----
NAME = "泡の細かさで選ぶ プロセッコ vs フランチャコルタ(リール6枚)"


def _media(caption, ts="2026-11-10T09:00:00+0900", pl="https://instagram.com/p/AAA/"):
    return {"id": "1", "permalink": pl, "timestamp": ts, "caption": caption, "media_product_type": "REELS"}


def _pending_row(v, name=NAME, date="2026-11-07", status="制作済み(未投稿)", ledger="シリーズ.md", loc="/x/bollicine"):
    vault.append_row(v, ledger, [name, "リール/資料", "製法軸", date, loc, status])


def test_confident_single_match_updates_status_to_posted_with_date_and_url(tmp_path):
    v = str(tmp_path)
    _pending_row(v)
    _pending_row(v, name="全然別のシリーズ", loc="/x/other")
    r = ls.reconcile_posts(v, [_media("泡の違い。プロセッコとフランチャコルタ、泡が細かいのは?")])
    rows = vault.all_rows(v, "シリーズ.md")
    assert rows[0][5] == "投稿済み(2026-11-10 https://instagram.com/p/AAA/)"
    assert rows[1][5] == "制作済み(未投稿)"
    assert len(r["updated"]) == 1


def test_post_before_creation_date_is_not_a_candidate(tmp_path):
    v = str(tmp_path)
    _pending_row(v, date="2026-11-12")
    r = ls.reconcile_posts(v, [_media("プロセッコとフランチャコルタ")])
    assert r["updated"] == [] and len(r["queued"]) == 1


def test_two_plausible_posts_go_to_queue_not_updated(tmp_path):
    v = str(tmp_path)
    _pending_row(v)
    r = ls.reconcile_posts(v, [_media("プロセッコとフランチャコルタ", pl="https://i/1"), _media("プロセッコ vs フランチャコルタ 泡の細かさで選ぶ", pl="https://i/2")])
    assert r["updated"] == [] and len(r["queued"]) == 1
    assert vault.all_rows(v, "シリーズ.md")[0][5] == "制作済み(未投稿)"


def test_no_match_goes_to_queue_once(tmp_path):
    v = str(tmp_path)
    _pending_row(v)
    for _ in range(2):
        ls.reconcile_posts(v, [_media("まったく関係ない投稿")])
    q = [l for l in _lines(tmp_path, "05_未確認キュー.md") if "｜投稿照合｜" in l]
    assert len(q) == 1


def test_rows_already_posted_or_registered_are_skipped(tmp_path):
    v = str(tmp_path)
    _pending_row(v, status="投稿済み(2026-11-01)")
    _pending_row(v, name="別", loc="/y", status="登録済み")
    r = ls.reconcile_posts(v, [_media("プロセッコとフランチャコルタ")])
    assert r == {"updated": [], "queued": []}


def test_append_only_ledgers_are_never_modified(tmp_path):
    v = str(tmp_path)
    _pending_row(v, ledger="投稿テーマ.md", status="未投稿")
    before = (tmp_path / "01_台帳" / "投稿テーマ.md").read_text(encoding="utf-8")
    ls.reconcile_posts(v, [_media("プロセッコとフランチャコルタ")])
    assert (tmp_path / "01_台帳" / "投稿テーマ.md").read_text(encoding="utf-8") == before


def test_empty_media_list_changes_nothing(tmp_path):
    v = str(tmp_path)
    _pending_row(v)
    assert ls.reconcile_posts(v, []) == {"updated": [], "queued": []}


def test_fetch_media_returns_none_without_token():
    assert ls.fetch_media_for_reconcile({}) is None


def test_fetch_media_swallows_network_errors(monkeypatch):
    import tools_instagram

    def boom(*a, **k):
        raise RuntimeError("net")
    monkeypatch.setattr(tools_instagram, "fetch_recent_media", boom)
    assert ls.fetch_media_for_reconcile({"META_ACCESS_TOKEN": "t", "META_IG_USER_ID": "u"}) is None


# ---- Task 5: 整合チェック ----
def _q(tmp_path):
    p = tmp_path / "05_未確認キュー.md"
    return [l for l in p.read_text(encoding="utf-8").splitlines() if l.count("｜") == 4 and not l.startswith("形式")] if p.exists() else []


def test_missing_path_is_queued(tmp_path):
    vault.append_row(str(tmp_path), "シリーズ.md", ["A", "リール", "x", "2026-11-01", str(tmp_path / "無い"), "登録済み"])
    r = ls.check_integrity(str(tmp_path), today="2026-11-21")
    assert r["missing_path"] == 1 and any("場所が存在しない" in l for l in _q(tmp_path))


def test_unconfirmed_location_is_queued_per_row(tmp_path):
    for n in ("A", "B"):
        vault.append_row(str(tmp_path), "配布物.md", [n, "pdf", "x", "2026-11-01", "(保存先未確認)", "登録済み"])
    r = ls.check_integrity(str(tmp_path), today="2026-11-21")
    assert r["unconfirmed_location"] == 2 and len(_q(tmp_path)) == 2


def test_stale_pending_status_is_queued(tmp_path):
    vault.append_row(str(tmp_path), "シリーズ.md", ["A", "リール", "x", "2026-11-01", "https://x", "制作済み(未投稿)"])
    vault.append_row(str(tmp_path), "シリーズ.md", ["B", "リール", "x", "2026-11-18", "https://y", "制作済み(未投稿)"])
    r = ls.check_integrity(str(tmp_path), today="2026-11-21")
    assert r["stale_status"] == 1


def test_url_locations_are_not_path_checked(tmp_path):
    vault.append_row(str(tmp_path), "シリーズ.md", ["A", "リール", "x", "2026-11-20", "https://x", "登録済み"])
    assert ls.check_integrity(str(tmp_path), today="2026-11-21")["missing_path"] == 0


def test_second_run_adds_nothing_and_broll_is_skipped(tmp_path):
    vault.append_row(str(tmp_path), "シリーズ.md", ["A", "リール", "x", "2026-11-01", "/無い/場所", "制作済み(未投稿)"])
    vault.append_row(str(tmp_path), "B-roll.md", ["2026-11-01", "k", "d", "1", "/無い/b-roll"])
    ls.check_integrity(str(tmp_path), today="2026-11-21")
    n = len(_q(tmp_path))
    ls.check_integrity(str(tmp_path), today="2026-11-21")
    assert len(_q(tmp_path)) == n and n == 2


def test_check_integrity_without_vault_returns_zeros():
    assert ls.check_integrity(None) == {"missing_path": 0, "unconfirmed_location": 0, "stale_status": 0}


# ---- Task 6: CLI ----
def test_cli_dry_run_writes_nothing(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    (v / "Claude outputs").mkdir(parents=True)
    vault.append_row(str(v), "シリーズ.md", ["A", "リール", "x", "2026-01-01", "/無い", "制作済み(未投稿)"])
    before = (v / "01_台帳" / "シリーズ.md").read_text(encoding="utf-8")
    monkeypatch.setattr(ls, "SEEN_FILE", str(tmp_path / "seen.json"))
    monkeypatch.setattr(ls.backfill, "DEFAULT_ARCHIVE", str(tmp_path / "no-archive"))
    monkeypatch.setattr(ls, "_load_env", lambda: (_ for _ in ()).throw(AssertionError("本物の.envを読んではいけない")))
    assert ls.main(["integrity", "--vault", str(v), "--dry-run"], load_env=False) == 0
    assert ls.main(["scan", "--vault", str(v), "--dry-run"], load_env=False) == 0
    assert not (v / "05_未確認キュー.md").exists() and not (tmp_path / "seen.json").exists()
    assert (v / "01_台帳" / "シリーズ.md").read_text(encoding="utf-8") == before


def test_default_vault_path_reads_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("WINE_VAULT_PATH", raising=False)
    f = tmp_path / ".env"
    f.write_text('OTHER=1\nWINE_VAULT_PATH="/x/y"\n', encoding="utf-8")
    assert vault.default_vault_path(str(f)) == "/x/y"
    monkeypatch.setenv("WINE_VAULT_PATH", "/z")
    assert vault.default_vault_path(str(f)) == "/z"


# ---- レビュー指摘の修正 ----
def test_unreadable_progress_file_is_not_overwritten(tmp_path):
    p = tmp_path / "02_進行中.md"
    p.write_bytes(b"\xff\xfe\x00bad")
    before = p.read_bytes()
    assert ls.declare_start(str(tmp_path), "a", "b") is False
    assert ls.queue_add(str(tmp_path), "k", "s", "/l", "r") is True  # キューは別ファイル(無ければ新規)
    q = tmp_path / "05_未確認キュー.md"
    q.write_bytes(b"\xff\xfe\x00bad")
    assert ls.queue_add(str(tmp_path), "k2", "s", "/l2", "r") is False
    assert q.read_bytes() == b"\xff\xfe\x00bad" and p.read_bytes() == before


def test_one_token_name_is_queued_not_auto_updated(tmp_path):
    v = str(tmp_path)
    vault.append_row(v, "州別.md", ["Toscana", "州", "x", "2025-01-01", "/x", "制作済み(未投稿)"])
    r = ls.reconcile_posts(v, [_media("Chianti Classico #toscana")])
    assert r["updated"] == [] and r["queued"] == ["Toscana"]


def test_hashtags_are_ignored_in_matching(tmp_path):
    v = str(tmp_path)
    _pending_row(v)
    r = ls.reconcile_posts(v, [_media("今日のワイン #プロセッコ #フランチャコルタ")])
    assert r["updated"] == []


def test_same_post_is_not_assigned_to_two_rows(tmp_path):
    v = str(tmp_path)
    _pending_row(v, name="泡の細かさで選ぶ プロセッコ vs フランチャコルタ(リール)", loc="/a")
    _pending_row(v, name="泡の細かさで選ぶ プロセッコ vs フランチャコルタ(カルーセル)", loc="/b")
    r = ls.reconcile_posts(v, [_media("プロセッコとフランチャコルタ")])
    assert r["updated"] == [] and len(r["queued"]) == 2


def test_empty_series_folder_waits_until_it_has_files(env):
    _scan(env)
    p = env["a"] / "リール素材" / "空から"
    p.mkdir()
    old = time.time() - 1000
    os.utime(p, (old, old))
    r = _scan(env)
    assert r["queued"] == [] and len(r["waiting"]) == 1
    _mk(p, "a.mp4")
    r = _scan(env)
    assert [x[0] for x in vault.all_rows(env["v"], "シリーズ.md")] == ["空から"]


def test_unreadable_root_is_baselined_only_once_it_becomes_readable(env, tmp_path):
    a = env["a"]
    a.chmod(0)
    try:
        r = _scan(env)
        assert vault.all_rows(env["v"], "シリーズ.md") == []
    finally:
        a.chmod(0o755)
    r = _scan(env)  # 読めるようになった最初の回は基準記録のみ
    assert r["registered"] == [] and r["queued"] == []
    _mk(a / "リール素材" / "本当に新規", "b.mp4")
    r = _scan(env)
    assert len(r["registered"]) == 1


def test_unverifiable_location_is_not_reported_missing(tmp_path):
    d = tmp_path / "locked"
    d.mkdir()
    (d / "f").write_text("x")
    vault.append_row(str(tmp_path), "シリーズ.md", ["A", "リール", "x", "2026-11-20", str(d / "f"), "登録済み"])
    d.chmod(0)
    try:
        r = ls.check_integrity(str(tmp_path), today="2026-11-21")
    finally:
        d.chmod(0o755)
    assert r["missing_path"] == 0
