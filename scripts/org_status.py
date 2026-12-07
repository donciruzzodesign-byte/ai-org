"""エージェントの開始・終了と次の実行予定を logs/status.json に記録する(組織図の画面が読む)。

記録の失敗で本来のタスクを止めないため、書き込みエラーは握りつぶす。
"""
import json
import os
from contextlib import contextmanager
from datetime import datetime

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "status.json")


def read() -> dict:
    try:
        with open(PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    # shortcut: ロックなし(runnerは1本・app.pyの同時利用はまれ)。同時実行が増えたら fcntl でロックする
    try:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        tmp = f"{PATH}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, PATH)
    except OSError as e:
        print(f"  ⚠️ 稼働状況の記録に失敗: {e}")


def _set_agent(agent: str, record: dict) -> None:
    data = read()
    data.setdefault("agents", {})[agent] = record
    _write(data)


@contextmanager
def running(agent: str, label: str):
    record = {"label": label, "started": datetime.now().isoformat(timespec="seconds"), "pid": os.getpid()}
    _set_agent(agent, record)
    try:
        yield
    except BaseException as e:
        record["error"] = str(e)[:300] or type(e).__name__
        raise
    finally:
        record["ended"] = datetime.now().isoformat(timespec="seconds")
        _set_agent(agent, record)


def heartbeat(jobs) -> None:
    """runnerの生存(pid)と、登録済みジョブの次回実行時刻を記録する。"""
    data = read()
    data["runner_pid"] = os.getpid()
    data["schedule"] = [
        {"job": j.job_func.__name__, "next": j.next_run.isoformat(timespec="seconds")} for j in jobs
    ]
    _write(data)
