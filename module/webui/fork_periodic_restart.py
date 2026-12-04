import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta

import yaml

from module.config.deep import deep_get
from module.config.utils import filepath_config, read_file
from module.logger import logger
from module.webui.emulator_probe import _emulator_info

"""
Fork module: periodic restart of the emulator and Alas.

Why: on this PC the BlueStacks 5 player (HD-Player.exe) grows its commit
charge to 85-104 GB over 2-6 days (Windows event 2004 since 2026-10-20, cause
unknown) until other programs die with 0xc000012d. Restarting it frees that.

Runs in the GUI process. instance_watchdog.check() calls check() every 60 s
after its own updater-busy return, so nothing below runs while an update or
this restart is in progress. A restart starts when all of these hold:
- switched on (`PeriodicRestart` in config/fork.yaml, off by default), or a
  one-shot request from the GUI popup (request_now()),
- due: the player has been up `PeriodicRestartDays` (2, at least 1), or its
  private bytes (commit) reached `PeriodicRestartMemoryGB` (50, at least 8,
  0 = off),
- no keyboard/mouse input for IDLE_SECONDS, so the player window never pops up
  while someone uses the PC (skipped for a request),
- the earliest enabled task is GAP_SECONDS away, or NO_GAP_FALLBACK_SECONDS
  passed since it became due (skipped for a request),
- updater idle (UPDATER_BUSY: "checking" too, check_update() writes its result
  over updater.state when it ends),
- no instance stopped by hand (the user may be using the emulator).

Step 1 runs right there on the TaskHandler thread, the same thread as
check_update()/schedule_update(): updater.state = STATE_BUSY. The updater
enters only from 0/1/"failed"/"finish", so the manual update button and the
03:50 auto update do nothing meanwhile, and instance_watchdog has STATE_BUSY
in its UPDATER_BUSY_STATES, so its whole tick (crash restart, manual-stop
resume, this check) rests too. Then a worker thread:
2. sets updater.event, the stop signal of an update: schedulers exit between
   tasks, within 5 s while waiting. It is not honoured while a scheduler waits
   for server maintenance, hence STOP_TIMEOUT. Instances that crashed in this
   GUI session go into the list too: after the reload the new watchdog only
   watches what it started itself, so they would stay dead.
3. kills the player: `--instance <name>` in its arguments, or the only player
   started without `--instance`. Unreadable arguments = cancel.
4. starts `<path> --instance <name>` and waits for sys.boot_completed over adb.
   adb only scans emulator ports at server start (and briefly after a
   disconnect), so the server is restarted when the serial stays missing;
   all schedulers are stopped at that point. Second failed boot = fail.
5. writes RECORD_FILE.
6. reloads the GUI like an update (config/reloadalas, _trigger_reload,
   clearup), which starts the listed instances again; the game is started by
   the scheduler itself (Restart task). Without a reload hook, the schedulers
   are restarted in place.
Cancel, fail and any unexpected error before the reload undo step 1 the way
the updater's cancel does: updater.state back, updater.event cleared, the
instances started again, next try after RETRY_SECONDS, a toast on failure.
Nothing in check() may raise (TaskHandler drops a task that raises).
"""

STATE_BUSY = "periodic restart"
UPDATER_BUSY = ("checking", "start", "wait", "run update", "reload", "cancel", STATE_BUSY)

SETTINGS_FILE = "./config/fork.yaml"
KEY_ENABLED = "PeriodicRestart"
KEY_DAYS = "PeriodicRestartDays"
KEY_MEMORY = "PeriodicRestartMemoryGB"
DEFAULT_DAYS = 2
DEFAULT_MEMORY_GB = 50
MIN_DAYS = 1
MIN_MEMORY_GB = 8
RECORD_FILE = "./log/fork_periodic_restart.json"

IDLE_SECONDS = 1800
GAP_SECONDS = 600
NO_GAP_FALLBACK_SECONDS = 12 * 3600
STOP_TIMEOUT = 1200
KILL_TIMEOUT = 30
BOOT_TIMEOUT = 300
ADB_RESCAN_SECONDS = 90
BOOT_SETTLE_SECONDS = 20
RETRY_SECONDS = 3600
CREATE_NO_WINDOW = 0x08000000

SKIP_TEXT = {
    "retry": "직전 시도가 취소되어 1시간 뒤 다시 시도",
    "manual": "직접 멈춘 ALAS가 있음",
    "no_instance": "실행 중인 ALAS가 없음",
    "emulator": "에뮬레이터 설정이 BlueStacks 5 하나가 아님",
    "idle": "PC 사용 중, 입력 없이 30분이 지나기를 기다림",
    "gap": "10분 안에 실행할 작업이 있음",
    "updater": "업데이터가 작업 중",
}
RESULT_TEXT = {"success": "성공", "cancel": "취소", "fail": "실패"}
# Shown in the popup while the worker runs, and in a failure detail
STAGE_TEXT = {
    "stop schedulers": "1/4 ALAS가 하던 작업을 끝내고 멈추기를 기다림",
    "stop emulator": "2/4 BlueStacks 끄기",
    "start emulator": "3/4 BlueStacks 켜고 안드로이드 부팅 기다림",
    "reload": "4/4 화면을 다시 불러오고 ALAS 시작",
}


# ---------- pure helpers, tested in tests/fork/test_periodic_restart.py ----------

def load_settings(path=SETTINGS_FILE):
    """
    Returns:
        dict: enabled (bool), days (float, 0 = uptime rule off),
            memory_gb (float, 0 = memory rule off). Unreadable file = off.
    """
    try:
        with open(path, mode="r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception:
        data = None
    if not isinstance(data, dict):
        data = {}

    def number(key, default, minimum):
        try:
            value = float(data.get(key, default))
        except (TypeError, ValueError):
            return float(default)
        if value <= 0:
            return 0.0
        # A tiny value would restart the emulator over and over
        return max(value, float(minimum))

    return {
        "enabled": data.get(KEY_ENABLED, False) is True,
        "days": number(KEY_DAYS, DEFAULT_DAYS, MIN_DAYS),
        "memory_gb": number(KEY_MEMORY, DEFAULT_MEMORY_GB, MIN_MEMORY_GB),
    }


def due_reason(uptime, private_bytes, days, memory_gb):
    """
    Args:
        uptime (float | None): Seconds since the player started.
        private_bytes (int | None): Commit charge of the player.
        days (float): Uptime rule, 0 = off.
        memory_gb (float): Memory rule, 0 = off.

    Returns:
        str | None: "uptime:<days>" or "memory:<GB>", None if not due.
    """
    if uptime is not None and days > 0 and uptime >= days * 86400:
        return f"uptime:{uptime / 86400:.1f}"
    if private_bytes is not None and memory_gb > 0 and private_bytes >= memory_gb * 2 ** 30:
        return f"memory:{private_bytes / 2 ** 30:.0f}"
    return None


def earliest_next_run(configs):
    """
    Args:
        configs (list[dict]): Instance configs, content of config/<name>.json.

    Returns:
        datetime | None: Earliest NextRun of an enabled task, None if none.
    """
    best = None
    for data in configs:
        if not isinstance(data, dict):
            continue
        for task in data.values():
            if not isinstance(task, dict):
                continue
            scheduler = task.get("Scheduler")
            if not isinstance(scheduler, dict) or scheduler.get("Enable") is not True:
                continue
            value = scheduler.get("NextRun")
            if isinstance(value, datetime):
                run = value
            else:
                try:
                    run = datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
            if best is None or run < best:
                best = run
    return best


def queue_free(now, next_run, due_since):
    """
    Returns:
        bool: True if no task is due within GAP_SECONDS, or the restart has
            waited NO_GAP_FALLBACK_SECONDS for such a gap already.
    """
    if next_run is None or (next_run - now).total_seconds() >= GAP_SECONDS:
        return True
    return due_since is not None and (now - due_since).total_seconds() >= NO_GAP_FALLBACK_SECONDS


def pick_players(candidates, inst):
    """
    Args:
        candidates (list[tuple[object, list[str] | None]]): (process, argv) of
            every process named like the player, argv None if unreadable.
        inst (str): BlueStacks instance name, e.g. Pie64.

    Returns:
        list | None: The processes to kill, empty if the player is not running.
            None if that can't be told safely: unreadable arguments, or several
            players started without `--instance` and none with ours.
    """
    if any(argv is None for _, argv in candidates):
        return None
    ours, bare = [], []
    for proc, argv in candidates:
        if "--instance" in argv:
            i = argv.index("--instance")
            if i + 1 < len(argv) and argv[i + 1] == inst:
                ours.append(proc)
        else:
            bare.append(proc)
    if ours:
        return ours
    if len(bare) > 1:
        return None
    return bare


def reason_text(reason):
    """
    Args:
        reason (str): From due_reason(), or "request".
    """
    kind, _, value = str(reason).partition(":")
    if kind == "uptime":
        return f"가동 {value}일"
    if kind == "memory":
        return f"예약 메모리 {value} GB"
    if kind == "request":
        return "지금 재시작 요청"
    return str(reason)


def status_lines(snap, now=None):
    """
    Args:
        snap (dict): From PeriodicRestart.snapshot().
        now (datetime): For tests.

    Returns:
        list[str]: Korean lines for the GUI popup.
    """
    now = now or datetime.now()
    days, memory_gb = snap["days"], snap["memory_gb"]
    rules = []
    if days > 0:
        rules.append(f"가동 {days:g}일")
    if memory_gb > 0:
        rules.append(f"예약 메모리 {memory_gb:g} GB")
    rule = " 또는 ".join(rules) if rules else "기준 없음"
    if snap["running"]:
        stage = snap.get("stage")
        lines = [
            f"상태: 재시작 진행 중, {STAGE_TEXT.get(stage, stage or '시작 준비')}",
            "끝나면 이 화면이 자동으로 새로고침됨",
        ]
    elif snap["enabled"]:
        lines = [f"상태: 켜짐, {rule}에 도달하면 재시작"]
    else:
        lines = ["상태: 꺼짐"]

    started = snap.get("player_started")
    if started is None:
        lines.append("BlueStacks: 꺼져 있거나 찾지 못함")
    else:
        uptime = (now - started).total_seconds() / 86400
        memory = snap.get("player_private")
        memory = "알 수 없음" if memory is None else f"{memory / 2 ** 30:.0f} GB"
        lines.append(
            f"BlueStacks: {uptime:.1f}일째 가동 ({started.strftime('%m-%d %H:%M')} 시작), 예약 메모리 {memory}"
        )
        if snap["enabled"] and days > 0 and not snap["running"]:
            due = started + timedelta(days=days)
            lines.append(
                f"다음 재시작: {due.strftime('%m-%d %H:%M')} 이후, "
                f"PC 입력이 30분 없고 다음 작업까지 10분 이상 남았을 때"
            )

    if snap.get("requested"):
        lines.append("지금 재시작 요청됨: 1분 안에 시작")
    skip = snap.get("skip")
    if skip and not snap["running"]:
        lines.append(f"기다리는 이유: {SKIP_TEXT.get(skip, skip)}")
    retry = snap.get("retry_after")
    if retry is not None and retry > now:
        lines.append(f"다음 시도: {retry.strftime('%m-%d %H:%M')} 이후")

    last = snap.get("last")
    if last:
        text = (
            f"마지막: {last.get('time', '?')[5:16].replace('T', ' ')} "
            f"{RESULT_TEXT.get(last.get('result'), last.get('result'))}, "
            f"{reason_text(last.get('reason'))}, {int(last.get('seconds') or 0) // 60}분 걸림"
        )
        if last.get("detail"):
            text += f", {last['detail']}"
        lines.append(text)
    else:
        lines.append("마지막: 기록 없음")
    lines.append(f"설정: {SETTINGS_FILE} 의 {KEY_DAYS}, {KEY_MEMORY}")
    return lines


# ---------- process and adb helpers ----------

def _candidates(path):
    """
    Returns:
        list[tuple[psutil.Process, list[str] | None]]: Processes with the
            executable name of `path`, argv None if unreadable.
    """
    import psutil
    exe = os.path.basename(str(path).replace("\\", "/")).lower()
    out = []
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info.get("name") or "").lower() != exe:
                continue
        except Exception:
            continue
        try:
            argv = proc.cmdline()
        except psutil.NoSuchProcess:
            continue
        except Exception:
            argv = None
        out.append((proc, argv))
    return out


def _player_stats(procs):
    """
    Returns:
        tuple[datetime | None, int | None]: Start time of the oldest process,
            total private bytes; None where unknown.
    """
    started, private = None, None
    for proc in procs or []:
        try:
            t = datetime.fromtimestamp(proc.create_time())
            started = t if started is None or t < started else started
        except Exception:
            pass
        try:
            info = proc.memory_info()
            private = (private or 0) + int(getattr(info, "private", info.vms))
        except Exception:
            pass
    return started, private


def _adb_path():
    try:
        from module.webui.setting import State
        path = State.deploy_config.AdbExecutable
    except Exception:
        path = None
    path = path or "./toolkit/Lib/site-packages/adbutils/binaries/adb.exe"
    return os.path.abspath(path) if os.path.exists(path) else "adb"


def _adb(adb, args, timeout, capture=False):
    """
    Returns:
        tuple[int | None, str, str]: return code (None on error or timeout),
            stdout, stderr. No console window. Without capture the output goes
            to DEVNULL, so a server started by this call can't hold our pipes.
    """
    pipe = subprocess.PIPE if capture else subprocess.DEVNULL
    try:
        r = subprocess.run(
            [adb] + list(args), stdin=subprocess.DEVNULL, stdout=pipe, stderr=pipe,
            timeout=timeout, creationflags=CREATE_NO_WINDOW,
        )
    except Exception as e:
        return None, "", repr(e)
    out = r.stdout.decode(errors="ignore") if capture and r.stdout else ""
    err = r.stderr.decode(errors="ignore") if capture and r.stderr else ""
    return r.returncode, out, err


def _boot_state(adb, serial):
    """
    Returns:
        str: "booted", "missing" (adb does not list the serial) or "starting".
    """
    _adb(adb, ["start-server"], 30)
    if ":" in serial:
        _adb(adb, ["connect", serial], 15, capture=True)
    code, out, err = _adb(adb, ["-s", serial, "shell", "getprop", "sys.boot_completed"], 15, capture=True)
    if code == 0 and out.strip() == "1":
        return "booted"
    if "not found" in err:
        return "missing"
    return "starting"


def _parse_time(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


class PeriodicRestart:
    def __init__(self):
        self._worker = None
        self._requested = False
        self._skip = None
        self._reloading = False
        self._stage = None
        self.record = self._load()
        # Polled every second by the aside switch of every session, so cached
        # here and refreshed on every check() and set_enabled()
        self.settings = load_settings()

    # ---------- GUI ----------

    @property
    def running(self):
        worker = self._worker
        return worker is not None and worker.is_alive()

    def aside_state(self):
        """
        Returns:
            str: "running", "on" or "off".
        """
        if self.running:
            return "running"
        return "on" if self.settings["enabled"] else "off"

    def set_enabled(self, enabled):
        enabled = bool(enabled)
        try:
            data = {}
            if os.path.exists(SETTINGS_FILE):
                with open(SETTINGS_FILE, mode="r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)
            if not isinstance(data, dict):
                data = {}
            data[KEY_ENABLED] = enabled
            data.setdefault(KEY_DAYS, DEFAULT_DAYS)
            data.setdefault(KEY_MEMORY, DEFAULT_MEMORY_GB)
            with open(SETTINGS_FILE, mode="w", encoding="utf-8") as f:
                yaml.safe_dump(data, f, default_flow_style=False)
        except Exception as e:
            logger.warning(f"periodic_restart: failed to save {SETTINGS_FILE}, {e!r}")
        self.settings = load_settings()
        if not enabled:
            self._set_due(None)
            self._skip = None
        logger.info(f"periodic_restart: {'enabled' if enabled else 'disabled'}, settings {self.settings}")

    def request_now(self):
        self._requested = True
        logger.info("periodic_restart: restart requested from the GUI, starts on the next watchdog tick")

    def snapshot(self):
        """
        Returns:
            dict: Everything status_lines() shows. Scans the process list once.
        """
        started, private = None, None
        try:
            names, _ = self._instances()
            target = self._emulator_for(names or ["alas"])
            if target is not None:
                procs = pick_players(_candidates(target[0]), target[1])
                started, private = _player_stats(procs)
        except Exception as e:
            logger.warning(f"periodic_restart: snapshot failed, {e!r}")
        return {
            "enabled": self.settings["enabled"],
            "days": self.settings["days"],
            "memory_gb": self.settings["memory_gb"],
            "running": self.running,
            "stage": self._stage,
            "requested": self._requested,
            "skip": self._skip,
            "last": self.record.get("last"),
            "retry_after": _parse_time(self.record.get("retry_after")),
            "player_started": started,
            "player_private": private,
        }

    # ---------- watchdog tick ----------

    def check(self):
        """
        Called by instance_watchdog.check() after its updater-busy return.
        Never raises.
        """
        try:
            self._check()
        except Exception as e:
            logger.warning(f"periodic_restart: check failed, {e!r}")

    def _check(self):
        from module.webui.instance_watchdog import idle_seconds
        from module.webui.updater import updater

        self.settings = load_settings()
        requested = self._requested
        if not self.settings["enabled"] and not requested:
            self._set_due(None)
            self._skip = None
            return
        if self.running:
            return
        now = datetime.now()
        retry = _parse_time(self.record.get("retry_after"))
        if not requested and retry is not None and now < retry:
            return self._skipped("retry")
        names, manual = self._instances()
        if manual:
            return self._skipped("manual", requested)
        if not names:
            return self._skipped("no_instance", requested)
        target = self._emulator_for(names)
        if target is None:
            return self._skipped("emulator", requested)

        if requested:
            reason = "request"
        else:
            procs = pick_players(_candidates(target[0]), target[1])
            started, private = _player_stats(procs)
            uptime = (now - started).total_seconds() if started is not None else None
            reason = due_reason(uptime, private, self.settings["days"], self.settings["memory_gb"])
            if reason is None:
                self._set_due(None)
                self._skip = None
                return
            due_since = _parse_time(self.record.get("due_since"))
            if due_since is None:
                due_since = now
                self._set_due(now)
                logger.info(f"periodic_restart: due ({reason}), waiting for an idle PC and a free task queue")
            idle = idle_seconds()
            if idle is None or idle < IDLE_SECONDS:
                return self._skipped("idle")
            configs = []
            for name in names:
                try:
                    configs.append(read_file(filepath_config(name)))
                except Exception:
                    pass
            if not queue_free(now, earliest_next_run(configs), due_since):
                return self._skipped("gap")
        if updater.state in UPDATER_BUSY:
            return self._skipped("updater")

        # Step 1 here on the TaskHandler thread, nothing of the updater can
        # run between the check above and this assignment
        previous = updater.state
        updater.state = STATE_BUSY
        self._requested = False
        self._skip = None
        self._reloading = False
        self._worker = threading.Thread(
            target=self._run, args=(previous, names, target, reason),
            name="fork_periodic_restart", daemon=True,
        )
        self._worker.start()

    def _skipped(self, key, requested=False):
        if key != self._skip:
            logger.info(f"periodic_restart: not now, {key}")
            self._skip = key
        if requested and key != "updater":
            self._requested = False
            logger.info(f"periodic_restart: request dropped, {key}")

    @staticmethod
    def _instances():
        """
        Returns:
            tuple[list[str], list[str]]: Instances to start again (running, or
                crashed in this GUI session), instances stopped by hand.
        """
        from module.webui.instance_watchdog import SENTINEL_MANUAL, InstanceWatchdog, instance_watchdog
        from module.webui.process_manager import ProcessManager

        names, manual = [], list(instance_watchdog._manual)
        for pm in list(ProcessManager._processes.values()):
            if pm.alive:
                names.append(pm.config_name)
                continue
            if pm._process is None:
                continue
            sentinel = InstanceWatchdog._last_sentinel(pm)
            if sentinel == SENTINEL_MANUAL:
                manual.append(pm.config_name)
            elif sentinel == "":
                names.append(pm.config_name)
        return names, manual

    @staticmethod
    def _emulator_for(names):
        """
        Returns:
            tuple[str, str, str] | None: (player path, instance, serial) shared
                by all names, None if not BlueStacks 5 HD-Player or not shared.
        """
        found = None
        for name in names:
            info = _emulator_info(name)
            if not isinstance(info, dict) or not info.get("path") or not info.get("name"):
                return None
            path = str(info["path"])
            if os.path.basename(path.replace("\\", "/")).lower() != "hd-player.exe":
                return None
            key = (path, str(info["name"]))
            if found is None:
                found = key
            elif found != key:
                return None
        if found is None:
            return None
        try:
            serial = str(deep_get(read_file(filepath_config(names[0])), "Alas.Emulator.Serial", "") or "")
        except Exception:
            serial = ""
        if not serial or serial == "auto":
            return None
        return found[0], found[1], serial

    # ---------- worker thread ----------

    def _run(self, previous, names, target, reason):
        from module.webui.process_manager import ProcessManager
        from module.webui.updater import updater

        started = time.time()
        self._stage = "stop schedulers"
        try:
            logger.hr("Periodic restart", level=1)
            logger.info(f"periodic_restart: reason {reason}, instances {names}, emulator {target}")
            managers = [ProcessManager.get_manager(name) for name in names]
            updater.event.set()
            if not self._wait_stopped(managers):
                return self._abort(previous, names, reason, started, "cancel",
                                   f"ALAS가 {STOP_TIMEOUT // 60}분 안에 하던 작업을 끝내지 않음")
            self._stage = "stop emulator"
            error = self._stop_emulator(target)
            if error:
                return self._abort(previous, names, reason, started, "cancel", error)
            self._stage = "start emulator"
            if not self._boot_emulator(target):
                logger.warning("periodic_restart: emulator did not boot, stopping and starting it once more")
                error = self._stop_emulator(target)
                if error or not self._boot_emulator(target):
                    return self._abort(previous, names, reason, started, "fail",
                                       error or "BlueStacks가 두 번 모두 부팅되지 않음", alert=True)
            self._stage = "reload"
            self._finish(previous, names, reason, started)
        except Exception as e:
            logger.exception(e)
            if self._reloading:
                return
            self._abort(previous, names, reason, started, "fail",
                        f"예상하지 못한 오류, {STAGE_TEXT.get(self._stage, self._stage)} 단계, {e!r}",
                        alert=True)

    @staticmethod
    def _wait_stopped(managers):
        deadline = time.monotonic() + STOP_TIMEOUT
        waiting = None
        while time.monotonic() < deadline:
            alive = [m.config_name for m in managers if m.alive]
            if not alive:
                logger.info("periodic_restart: all schedulers stopped")
                return True
            if alive != waiting:
                logger.info(f"periodic_restart: waiting for {alive} to finish the current task")
                waiting = alive
            time.sleep(2)
        return False

    @staticmethod
    def _stop_emulator(target):
        """
        Returns:
            str: Error text, empty on success (also when nothing was running).
        """
        import psutil
        procs = pick_players(_candidates(target[0]), target[1])
        if procs is None:
            return "BlueStacks 프로세스를 하나로 특정하지 못함"
        for proc in procs:
            logger.info(f"periodic_restart: killing emulator pid {proc.pid}")
            try:
                # TerminateProcess on Windows, same as upstream's emulator stop
                proc.kill()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(procs, timeout=KILL_TIMEOUT)
        if alive:
            return f"강제 종료 {KILL_TIMEOUT}초 뒤에도 BlueStacks가 남아 있음"
        time.sleep(5)
        return ""

    @staticmethod
    def _boot_emulator(target):
        """
        Returns:
            bool: Android reported boot completed within BOOT_TIMEOUT.
        """
        path, inst, serial = target
        logger.info(f"periodic_restart: starting {path} --instance {inst}")
        # Same as upstream's emulator start: a separate process, not killed
        # with the GUI process on reload
        subprocess.Popen([path, "--instance", inst], close_fds=True, cwd=os.path.dirname(path) or None)
        adb = _adb_path()
        begin = rescan = time.monotonic()
        while time.monotonic() - begin < BOOT_TIMEOUT:
            time.sleep(5)
            state = _boot_state(adb, serial)
            if state == "booted":
                logger.info(f"periodic_restart: android booted after {time.monotonic() - begin:.0f}s")
                time.sleep(BOOT_SETTLE_SECONDS)
                return True
            if state == "missing" and time.monotonic() - rescan >= ADB_RESCAN_SECONDS:
                logger.info(f"periodic_restart: {serial} not listed by adb, restarting the adb server")
                _adb(adb, ["kill-server"], 15)
                rescan = time.monotonic()
        return False

    def _finish(self, previous, names, reason, started):
        from module.webui.process_manager import ProcessManager
        from module.webui.setting import State
        from module.webui.updater import updater

        self._save_result("success", reason, "", started, retry=False)
        if State.restart_event is None:
            logger.info("periodic_restart: GUI reload unavailable, restarting the schedulers only")
            updater.state = previous
            updater.event.clear()
            ProcessManager.restart_processes(names, updater.event)
            return
        logger.info(f"periodic_restart: reloading the GUI, then starting {names}")
        with open("./config/reloadalas", mode="w") as f:
            f.writelines(name + "\n" for name in names)
        from module.webui.app import clearup
        self._reloading = True
        updater._trigger_reload(2)
        clearup()

    def _abort(self, previous, names, reason, started, result, detail, alert=False):
        from module.webui.process_manager import ProcessManager
        from module.webui.updater import updater

        logger.warning(f"periodic_restart: {result}, {detail}")
        try:
            self._save_result(result, reason, detail, started, retry=True)
        except Exception as e:
            logger.warning(f"periodic_restart: failed to save the result, {e!r}")
        # Same order as the updater's cancel
        updater.state = previous
        updater.event.clear()
        try:
            ProcessManager.restart_processes(names, updater.event)
        except Exception as e:
            logger.warning(f"periodic_restart: failed to restart {names}, {e!r}")
        if alert:
            self._notice(f"BlueStacks 정기 재시작 실패: {detail}. ALAS는 다시 켰습니다.")

    @staticmethod
    def _notice(text):
        try:
            from module.webui.instance_watchdog import taskbar_alert
            notice = getattr(taskbar_alert, "notice", None)
            if notice is not None:
                notice("BlueStacks 정기 재시작", text)
        except Exception as e:
            logger.warning(f"periodic_restart: toast failed, {e!r}")

    # ---------- record file ----------

    def _save_result(self, result, reason, detail, started, retry):
        now = datetime.now()
        self.record["last"] = {
            "time": now.isoformat(timespec="seconds"),
            "result": result,
            "reason": reason,
            "detail": detail,
            "seconds": int(time.time() - started),
        }
        if result == "success":
            self.record["due_since"] = None
        self.record["retry_after"] = (
            (now + timedelta(seconds=RETRY_SECONDS)).isoformat(timespec="seconds") if retry else None
        )
        self._save()

    def _set_due(self, value):
        value = value.isoformat(timespec="seconds") if value is not None else None
        if self.record.get("due_since") != value:
            self.record["due_since"] = value
            self._save()

    def _save(self):
        try:
            with open(RECORD_FILE, mode="w", encoding="utf-8") as f:
                json.dump(self.record, f, indent=1)
        except Exception as e:
            logger.warning(f"periodic_restart: failed to save {RECORD_FILE}, {e!r}")

    @staticmethod
    def _load():
        try:
            with open(RECORD_FILE, mode="r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {"last": None, "due_since": None, "retry_after": None}


periodic_restart = PeriodicRestart()


if __name__ == "__main__":
    # Read-only look at what the GUI would show, no restart
    for line in status_lines(periodic_restart.snapshot()):
        print(line)
