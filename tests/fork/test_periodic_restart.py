"""
Unit tests of module/webui/fork_periodic_restart.py (fork). No process is
killed or started and no adb is called: the process list, the configs, the
updater, the watchdog and ProcessManager are fakes.

Order matters: module.logger and module.webui chdir to the repository root on
import, so both come first, then the chdir to the scratch directory (its own
config/ and log/), see .claude/rules/recovery.md "Testing".

Run from the repository root, no pytest needed:
    ./toolkit/python.exe -m tests.fork.test_periodic_restart
"""
import os
import sys
import tempfile
import threading
import traceback
import types
from datetime import datetime, timedelta

import module.logger  # noqa: F401  (chdir to repo root happens here)
import module.webui  # noqa: F401  (deploy.logger chdir's too)
import module.webui.fork_periodic_restart as pr

SCRATCH = tempfile.mkdtemp(prefix="alas_fork_periodic_test_")
os.chdir(SCRATCH)
os.makedirs("config", exist_ok=True)
os.makedirs("log", exist_ok=True)

GB = 2 ** 30
NOW = datetime(2026, 12, 6, 4, 0, 0)
INFO = {"Emulator": "BlueStacks5", "name": "Pie64", "path": "C:/Program Files/BlueStacks_nxt/HD-Player.exe"}
PLAYER = ["C:\\Program Files\\BlueStacks_nxt\\HD-Player.exe", "--instance", "Pie64"]


def write_settings(text):
    with open("config/fork.yaml", mode="w", encoding="utf-8") as f:
        f.write(text)


# ---------- fakes for the lazy imports inside the module ----------

class FakePM:
    def __init__(self, name, alive=True, started=True, sentinel=""):
        self.config_name = name
        self._alive = alive
        self._process = object() if started else None
        self.sentinel = sentinel

    @property
    def alive(self):
        return self._alive


class FakeProcessManager:
    _processes = {}
    restarted = []

    @classmethod
    def get_manager(cls, name):
        return cls._processes[name]

    @classmethod
    def restart_processes(cls, instances=None, ev=None):
        cls.restarted.append(list(instances or []))


updater = types.SimpleNamespace(state=0, event=threading.Event())
watchdog = types.SimpleNamespace(_manual={})
idle = {"seconds": 3600.0}
notices = []


class FakeWatchdogClass:
    @staticmethod
    def _last_sentinel(pm):
        return pm.sentinel


mod = types.ModuleType("module.webui.process_manager")
mod.ProcessManager = FakeProcessManager
sys.modules["module.webui.process_manager"] = mod
mod = types.ModuleType("module.webui.updater")
mod.updater = updater
sys.modules["module.webui.updater"] = mod
mod = types.ModuleType("module.webui.instance_watchdog")
mod.idle_seconds = lambda: idle["seconds"]
mod.SENTINEL_MANUAL = "Reason: Manual stop"
mod.InstanceWatchdog = FakeWatchdogClass
mod.instance_watchdog = watchdog
mod.taskbar_alert = types.SimpleNamespace(notice=lambda title, body: notices.append(body))
sys.modules["module.webui.instance_watchdog"] = mod

CONFIG = {
    "Alas": {"Emulator": {"Serial": "emulator-5554"}},
    "Main": {"Scheduler": {"Enable": True, "NextRun": "2026-12-06 05:00:00"}},
}
pr._emulator_info = lambda name: INFO
pr.filepath_config = lambda name: name
pr.read_file = lambda path: CONFIG
pr._candidates = lambda path: [("player", PLAYER)]
player = {"started": NOW - timedelta(days=3), "private": 5 * GB}
pr._player_stats = lambda procs: (player["started"], player["private"])


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


pr.datetime = FrozenDatetime


def fresh(enabled=True):
    """New PeriodicRestart with a recording worker, default fakes restored."""
    write_settings(f"PeriodicRestart: {'true' if enabled else 'false'}\n")
    try:
        os.remove(pr.RECORD_FILE)
    except FileNotFoundError:
        pass
    updater.state = 0
    updater.event.clear()
    watchdog._manual = {}
    idle["seconds"] = 3600.0
    player["started"] = NOW - timedelta(days=3)
    player["private"] = 5 * GB
    CONFIG["Main"]["Scheduler"]["NextRun"] = "2026-12-06 05:00:00"
    FakeProcessManager._processes = {"alas": FakePM("alas")}
    FakeProcessManager.restarted = []
    notices.clear()
    p = pr.PeriodicRestart()
    p.calls = []
    p._run = lambda *args: p.calls.append(args)
    return p


def started_worker(p):
    if p._worker is not None:
        p._worker.join(timeout=5)
    return p.calls


# ---------- pure helpers ----------

def test_settings_defaults_when_missing():
    os.remove("config/fork.yaml") if os.path.exists("config/fork.yaml") else None
    s = pr.load_settings()
    assert s == {"enabled": False, "days": 2.0, "memory_gb": 50.0}, s


def test_settings_limits():
    write_settings("PeriodicRestart: 'true'\nPeriodicRestartDays: 0.1\nPeriodicRestartMemoryGB: 3\n")
    s = pr.load_settings()
    # Only a real boolean switches it on; tiny values are raised to the minimum
    assert s == {"enabled": False, "days": 1.0, "memory_gb": 8.0}, s
    write_settings("PeriodicRestart: true\nPeriodicRestartDays: 0\nPeriodicRestartMemoryGB: abc\n")
    s = pr.load_settings()
    assert s == {"enabled": True, "days": 0.0, "memory_gb": 50.0}, s


def test_due_reason():
    day = 86400
    assert pr.due_reason(1.9 * day, 5 * GB, 2, 50) is None
    assert pr.due_reason(2.0 * day, 5 * GB, 2, 50) == "uptime:2.0"
    assert pr.due_reason(0.5 * day, 51 * GB, 2, 50) == "memory:51"
    assert pr.due_reason(9 * day, 5 * GB, 0, 50) is None
    assert pr.due_reason(0.5 * day, 99 * GB, 2, 0) is None
    assert pr.due_reason(None, None, 2, 50) is None


def test_earliest_next_run():
    configs = [{
        "Alas": {"Emulator": {}},
        "Main": {"Scheduler": {"Enable": True, "NextRun": "2026-12-06 05:00:00"}},
        "Event": {"Scheduler": {"Enable": True, "NextRun": "2026-12-06 04:30:00"}},
        "Daily": {"Scheduler": {"Enable": False, "NextRun": "2026-12-06 04:01:00"}},
        "Bad": {"Scheduler": {"Enable": True, "NextRun": "not a time"}},
    }]
    assert pr.earliest_next_run(configs) == datetime(2026, 12, 6, 4, 30)
    assert pr.earliest_next_run([{"Main": {"Scheduler": {"Enable": False}}}]) is None


def test_queue_free():
    assert pr.queue_free(NOW, None, None)
    assert not pr.queue_free(NOW, NOW + timedelta(minutes=5), NOW)
    assert pr.queue_free(NOW, NOW + timedelta(minutes=15), NOW)
    # Waited 13 h for a gap: go anyway, the running task still finishes
    assert pr.queue_free(NOW, NOW + timedelta(minutes=5), NOW - timedelta(hours=13))


def test_pick_players():
    ours = ("ours", PLAYER)
    other = ("other", ["HD-Player.exe", "--instance", "Nougat32"])
    bare = ("bare", ["HD-Player.exe"])
    assert pr.pick_players([ours, other], "Pie64") == ["ours"]
    assert pr.pick_players([ours, bare], "Pie64") == ["ours"]
    assert pr.pick_players([bare], "Pie64") == ["bare"]
    assert pr.pick_players([other], "Pie64") == []
    assert pr.pick_players([], "Pie64") == []
    assert pr.pick_players([bare, ("bare2", ["HD-Player.exe"])], "Pie64") is None
    assert pr.pick_players([ours, ("locked", None)], "Pie64") is None


def test_status_lines():
    snap = {
        "enabled": True, "days": 2.0, "memory_gb": 50.0, "running": False, "requested": False,
        "skip": "idle", "retry_after": None,
        "last": {"time": "2026-12-04T04:12:00", "result": "success", "reason": "uptime:2.1",
                 "detail": "", "seconds": 312},
        "player_started": NOW - timedelta(days=1, hours=12), "player_private": 6 * GB,
    }
    text = "\n".join(pr.status_lines(snap, now=NOW))
    assert "켜짐, 가동 2일 또는 예약 메모리 50 GB" in text, text
    assert "1.5일째 가동" in text and "예약 메모리 6 GB" in text, text
    assert "다음 재시작: 12-06 16:00 이후" in text, text
    assert "PC 사용 중" in text, text
    assert "마지막: 12-04 04:12 성공, 가동 2.1일, 5분 걸림" in text, text
    snap.update(enabled=False, player_started=None, last=None, skip=None)
    text = "\n".join(pr.status_lines(snap, now=NOW))
    assert "상태: 꺼짐" in text and "찾지 못함" in text and "기록 없음" in text, text
    snap.update(enabled=True, running=True, stage="start emulator")
    text = "\n".join(pr.status_lines(snap, now=NOW))
    assert "재시작 진행 중, 3/4 BlueStacks 켜고" in text and "새로고침" in text, text
    assert "다음 재시작" not in text, text


# ---------- check(): the conditions and step 1 ----------

def test_starts_when_due_and_idle():
    p = fresh()
    p.check()
    calls = started_worker(p)
    assert updater.state == pr.STATE_BUSY
    assert len(calls) == 1, calls
    previous, names, target, reason = calls[0]
    assert previous == 0 and names == ["alas"], calls
    assert target == (INFO["path"], "Pie64", "emulator-5554"), target
    assert reason == "uptime:3.0", reason


def test_disabled_does_nothing():
    p = fresh(enabled=False)
    p.check()
    assert started_worker(p) == [] and updater.state == 0


def test_not_due_yet():
    p = fresh()
    player["started"] = NOW - timedelta(days=1)
    p.check()
    assert started_worker(p) == [] and updater.state == 0


def test_memory_rule_brings_it_forward():
    p = fresh()
    player["started"] = NOW - timedelta(hours=10)
    player["private"] = 60 * GB
    p.check()
    calls = started_worker(p)
    assert len(calls) == 1 and calls[0][3] == "memory:60", calls


def test_waits_for_idle_pc():
    p = fresh()
    idle["seconds"] = 60.0
    p.check()
    assert started_worker(p) == [] and p._skip == "idle" and updater.state == 0
    # Due time is kept for the 12 h fallback
    assert p.record["due_since"] == NOW.isoformat(timespec="seconds"), p.record


def test_waits_for_a_gap_then_falls_back():
    p = fresh()
    CONFIG["Main"]["Scheduler"]["NextRun"] = "2026-12-06 04:05:00"
    p.check()
    assert started_worker(p) == [] and p._skip == "gap"
    p.record["due_since"] = (NOW - timedelta(hours=13)).isoformat(timespec="seconds")
    p.check()
    assert len(started_worker(p)) == 1


def test_manual_stop_skips():
    p = fresh()
    FakeProcessManager._processes["alas"] = FakePM("alas", alive=False, sentinel="Reason: Manual stop")
    p.check()
    assert started_worker(p) == [] and p._skip == "manual"
    p = fresh()
    watchdog._manual = {"alas": 1.0}
    p.check()
    assert started_worker(p) == [] and p._skip == "manual"


def test_crashed_instance_is_restarted_too():
    p = fresh()
    FakeProcessManager._processes["other"] = FakePM("other", alive=False, sentinel="")
    FakeProcessManager._processes["never"] = FakePM("never", alive=False, started=False)
    FakeProcessManager._processes["done"] = FakePM("done", alive=False, sentinel="Reason: Finish")
    p.check()
    calls = started_worker(p)
    assert calls and calls[0][1] == ["alas", "other"], calls


def test_updater_busy_skips():
    for state in ("checking", "wait", "reload"):
        p = fresh()
        updater.state = state
        p.check()
        assert started_worker(p) == [] and updater.state == state and p._skip == "updater"


def test_request_ignores_due_and_idle():
    p = fresh(enabled=False)
    player["started"] = NOW - timedelta(hours=1)
    idle["seconds"] = 0.0
    p.request_now()
    p.check()
    calls = started_worker(p)
    assert len(calls) == 1 and calls[0][3] == "request" and not p._requested, calls


def test_request_dropped_on_manual_stop():
    p = fresh()
    watchdog._manual = {"alas": 1.0}
    p.request_now()
    p.check()
    assert started_worker(p) == [] and not p._requested


def test_no_second_start_while_running():
    p = fresh()
    release = threading.Event()
    p._run = lambda *args: (p.calls.append(args), release.wait(5))
    p.check()
    updater.state = 0  # as if something reset it, the running worker still blocks
    p.check()
    release.set()
    p._worker.join(timeout=5)
    assert len(p.calls) == 1, p.calls


def test_retry_wait_after_cancel():
    p = fresh()
    p.record["retry_after"] = (NOW + timedelta(minutes=30)).isoformat(timespec="seconds")
    p.check()
    assert started_worker(p) == [] and p._skip == "retry"


# ---------- worker: cancel, fail and unexpected errors undo step 1 ----------

def worker_ready(p):
    """PeriodicRestart whose real _run uses fake steps."""
    del p._run
    p._wait_stopped = lambda managers: True
    p._stop_emulator = lambda target: ""
    p._boot_emulator = lambda target: True
    p.finished = []
    p._finish = lambda *args: p.finished.append(args)
    return p


def run_worker(p):
    updater.state = pr.STATE_BUSY
    p._run(1, ["alas"], (INFO["path"], "Pie64", "emulator-5554"), "uptime:2.0")


def test_worker_success_reaches_reload():
    p = worker_ready(fresh())
    run_worker(p)
    assert len(p.finished) == 1 and FakeProcessManager.restarted == []
    assert updater.event.is_set()


def test_worker_cancel_when_schedulers_keep_running():
    p = worker_ready(fresh())
    p._wait_stopped = lambda managers: False
    run_worker(p)
    assert updater.state == 1 and not updater.event.is_set()
    assert FakeProcessManager.restarted == [["alas"]]
    assert p.record["last"]["result"] == "cancel" and p.record["retry_after"], p.record
    assert notices == []


def test_worker_fail_after_two_boots():
    p = worker_ready(fresh())
    boots = []
    p._boot_emulator = lambda target: boots.append(1) and False
    run_worker(p)
    assert len(boots) == 2 and updater.state == 1 and not updater.event.is_set()
    assert FakeProcessManager.restarted == [["alas"]] and p.record["last"]["result"] == "fail"
    assert len(notices) == 1, notices


def test_worker_unexpected_error_undoes_step_1():
    p = worker_ready(fresh())

    def boom(target):
        raise PermissionError("AccessDenied")

    p._stop_emulator = boom
    run_worker(p)
    assert updater.state == 1 and not updater.event.is_set()
    assert FakeProcessManager.restarted == [["alas"]]
    assert "2/4 BlueStacks 끄기" in p.record["last"]["detail"], p.record
    assert len(notices) == 1


def test_record_survives_reload():
    p = fresh()
    p._save_result("success", "uptime:2.0", "", 0, retry=False)
    again = pr.PeriodicRestart()
    assert again.record["last"]["result"] == "success" and again.record["retry_after"] is None


if __name__ == "__main__":
    failures = 0
    names = [n for n in list(globals()) if n.startswith("test_")]
    for name in names:
        try:
            globals()[name]()
            print(f"ok   {name}")
        except Exception:
            failures += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"{len(names) - failures}/{len(names)} passed, scratch {SCRATCH}")
    sys.exit(1 if failures else 0)
