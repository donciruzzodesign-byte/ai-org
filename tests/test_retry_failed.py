from datetime import datetime

import runner
from scripts import retry_failed


def _log(root, date, body):
    month = root / date[:7]
    month.mkdir(parents=True, exist_ok=True)
    (month / f"{date}.txt").write_text(body, encoding="utf-8")


def test_pending_picks_only_recent_unresolved_failures(tmp_path):
    _log(tmp_path, "2026-11-01", "\n=== 日曜：反応分析レポート (20:00) ===\n[失敗]\n")  # 7日より前
    _log(tmp_path, "2026-12-07", "\n=== 火曜：動画台本作成 (09:00) ===\n[失敗]\n"
                                 "\n=== 火曜：ワイン動画素材生成 (11:00) ===\n[失敗]\n"  # 対象外
                                 "\n=== 火曜：Express素材生成 (09:30) ===\n[失敗]\n"
                                 "\n=== 火曜：Express素材生成（ワイン） (10:00) ===\nok\n")  # 後で成功
    state = str(tmp_path / "retried.json")
    today = datetime(2026, 12, 8)
    found = retry_failed.pending(str(tmp_path), state, today)
    assert [f[1] for f in found] == ["tuesday_task"]
    retry_failed.mark(state, found[0][3])
    assert retry_failed.pending(str(tmp_path), state, today) == []


def test_retry_runs_once_with_failed_days_context(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "__file__", str(tmp_path / "runner.py"))
    date = datetime.now().strftime("%Y-%m-%d")
    _log(tmp_path / "logs", date, "\n=== 火曜：動画台本作成 (00:00) ===\n[失敗]\n")
    calls = []

    def failing_again():
        calls.append(runner._context_date.strftime("%Y-%m-%d"))
        runner.save_log("[失敗]\nx", "火曜：動画台本作成")

    monkeypatch.setattr(runner, "tuesday_task", failing_again)
    runner.retry_failed_tasks()
    runner.retry_failed_tasks()
    assert calls == [date]
    assert runner._context_date is None


def test_task_names_exist_in_runner():
    assert all(callable(getattr(runner, name)) for name in retry_failed.TASKS.values())
