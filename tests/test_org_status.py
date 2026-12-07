import pytest
import schedule

import runner
from scripts import org_dashboard, org_status


def test_running_records_start_end_and_error():
    with org_status.running("creator", "台本"):
        assert org_dashboard.snapshot()["agents"]["creator"]["running"] is True
    assert org_dashboard.snapshot()["agents"]["creator"]["running"] is False
    with pytest.raises(ValueError):
        with org_status.running("creator", "台本"):
            raise ValueError("boom")
    assert org_status.read()["agents"]["creator"]["error"] == "boom"


def test_every_scheduled_job_has_an_owner():
    schedule.clear()
    runner.register_schedules(coffee_enabled=True, video_enabled=True)
    names = {j.job_func.__name__ for j in schedule.jobs}
    schedule.clear()
    assert names <= set(org_dashboard.JOBS)


def test_log_history_reads_headers_and_failures(tmp_path):
    month = tmp_path / "2026-12"
    month.mkdir()
    (month / "2026-12-06.txt").write_text(
        "\n=== Notion→Obsidian取り込み (21:00) ===\n[失敗]\nx\n\n=== 火曜：note記事作成（ワイン） (13:00) ===\nok\n",
        encoding="utf-8")
    history = org_dashboard.log_history(str(tmp_path))
    assert history["sync"][0]["failed"] is True
    assert history["creator"][0] == {"at": "2026-12-06 13:00", "label": "火曜：note記事作成（ワイン）", "failed": False}
