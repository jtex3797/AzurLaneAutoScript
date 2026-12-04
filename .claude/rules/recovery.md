---
paths:
  - "alas.py"
  - "module/fork_recovery.py"
  - "module/webui/process_manager.py"
  - "module/webui/instance_watchdog.py"
  - "module/os/map.py"
  - "module/os/fork_auto_search_watch.py"
  - "module/fork_maintenance_login.py"
  - "module/server_checker.py"
---
# Fork conventions: recover instead of stopping

Six layers keep the bot running without a human. Upstream `alas.py` is untouched.

1. Scheduler process, `module/fork_recovery.py` (`ForkAzurLaneAutoScript`, subclass of `alas.AzurLaneAutoScript`).
   Hooked by one added import line in `ProcessManager.run_process()`: scheduler loop only, single functions and
   `python alas.py` still run the upstream class.
   - `GamePageUnknownError`: upstream calls `exit(1)` inside its `except` block. The subclass catches the
     `SystemExit` whose `__context__` is that error, queues task `Restart` and returns False. Upstream has
     already saved the dump and sent its "crashed" push by then.
   - Same task failing 3 times: `handle_task_failure()` runs before `loop()` counts the failure, postpones the
     task (30/60/120/240 min, back to 30 after a success) and sets `failure_record[task] = -1` so `loop()`
     lands on 0 instead of exiting. Task `Restart` is left alone and still exits.
   - Logs "fleet lost the battle" when the last screenshot matches `OPTS_INFO_D` / `BATTLE_STATUS_D`. Auto
     search has no handler for the defeat pages, so a lost battle shows up as `GameStuckError`.
     A battle still running (any PAUSE skin, `Combat.is_combat_executing()`) counts too: PAUSE is a 180s long
     wait button, so a weak fleet in a 3+ min battle also ends as `GameStuckError` (Main 15-2, 2026-10-05).
     A postpone round with such a failure uses 30/60/360 min instead (user's choice: rest 6 h after 1 h).
   - 3 different tasks postponed within 120 min = game or emulator broken, not one task: `get_next_task()`
     closes the game and waits 180 min (`rest()`, config edits from GUI don't end it), then queues `Restart`.
     One task failing forever never triggers it (its own ladder handles that), nor do battle-lost rounds (a
     weak fleet) or OpSi stall rounds (layer 4 sets `device.fork_auto_search_stalled` before raising); the
     game still works for other tasks. In memory: a scheduler restart (GUI update) ends the rest early.
   - Error dumps `log/error/<ms>` older than 14 days are removed at scheduler start and after each new dump.
2. GUI process, crash path of `module/webui/instance_watchdog.py`: see `.claude/rules/webui.md`. It also drives
   the taskbar alert (`module/webui/fork_taskbar_alert.py`, red badge + flash on the Alas window, toast when
   hidden) on crash / give-up / recovery; described there too.
3. GUI process, manual-stop resume in the same file.
4. OpSi auto search stall, `module/os/fork_auto_search_watch.py`. No line in `module/os/map.py`:
   `ForkAzurLaneAutoScript.run()` calls `install()` for `opsi*` tasks, which wraps `OSMap.os_auto_search_daemon`
   once per process. Detection is upstream's (2026-11-14): with auto search ON, an unchanged walk counter lets the
   60s stuck timer raise `GameStuckError`. The wrapper catches the first one on an auto search map, clicks
   `AUTO_SEARCH_OS_MAP_OPTION_ON` (the daemon turns it back on) and runs the daemon again; a second one in the
   same call sets `device.fork_auto_search_stalled` and raises, so layer 1 applies without the global rest.
   Scheduler loop only: GUI single functions and `python alas.py` get upstream's restart without the retry.
   The old fork check (360s without battle or click) never fired from 2026-10-07 to 2026-11-20 and was dropped.
5. JP maintenance login probe, `module/fork_maintenance_login.py`, hooked by `ForkAzurLaneAutoScript.checker`
   (`ForkServerChecker(ServerChecker)`). While the status API reports maintenance, `wait_until_available()` reads
   the announced end from the GUI's `log/fork_maintenance.json` every 10 s (a corrected notice moves the window)
   and, from 30 min before that end until 12 h after it, polls the API every 120 s and calls
   `maintenance_probe()` every 10 min: JP instance only, skipped while `emulator_probe` says the emulator is off
   (or unknown and no device exists yet, creating one may start it). The probe restarts the game (not within 30 min
   of a probe clicking `LOGIN_GAME_UPDATE`: a probe during the download sees no button and ends stuck after
   60 s, so a "next probe only" rule killed long downloads; a probe that clicks `MAINTENANCE_ANNOUNCE` after
   the last download click, a server popup, ends that 30 min early), runs upstream `handle_app_login()` with a
   480 s cap and counts as open only on 3 frames of page_main (the login also returns after a page_main popup).
   Open = available + recovered, so `loop()` queues `Restart` as after an API recovery. Login assets are imported
   inside `run_probe()`: `Button.__init__` fixes the server path at import and the default server is `cn`.
   After an open probe the first "maintenance" answer of a lagging API within 30 min, and every other one within
   60 s of it, is overridden (one `GamePageUnknownError` calls `check_now()` twice); later answers are followed.
   Seen live 2026-11-05 (late opening, API still down 1.5 h past the end): a restart during maintenance offers
   `LOGIN_GAME_UPDATE` and the download completes; then POPUP_CONFIRM_LOGIN, MAINTENANCE_ANNOUNCE and 12
   LOGIN_CHECK taps end the probe as closed in about 1.5 min. `run_probe()` returns the download state as
   True (clicked, may still run) / False (popup seen, done) / None (unknown, keep the 30 min as is).
   Tests: `./toolkit/python.exe -m tests.fork.test_fork_maintenance_login`.
6. Pages the game opens by itself after login, `module/fork_login_popups.py`. No line in `module/handler/login.py`
   or `module/ui/ui.py`: `ForkAzurLaneAutoScript.run()` and `maintenance_probe()` call `install()`, which wraps
   `InfoHandler.handle_popup_confirm` once per process and acts only for the names `'LOGIN'` (login loop) and
   `'UI_ADDITIONAL'` (`ui_additional()`). Seen live on JP 2026-12-03 (selective rerun 12/3 - 12/10): the rerun
   select page (`RERUN_SELECT_CHECK`, upstream dismisses it in `ui_additional()` only) and a notebook-style
   event list with a "今日はこれ以上表示しない" box (asset `assets/jp/fork_login/EVENT_LIST_NOTE_BACK.png`, its
   back label leads to page_main) left the login waiting 180 s three times, so task `Restart` gave up.
   If upstream renames those two `handle_popup_confirm` names the patch silently stops acting.
   Offline check against saved dumps: `InfoHandler.__new__` plus `interval_timer = {}`, a fake config and a fake
   device (`image`, `click`, `stuck_record_add`), with `module.config.server.server = 'jp'` set before the imports.

Not recovery, but hooked here: option `EventGeneral.CoalitionEntrance`
- `module/fork_coalition_entrance.py`, `install(config)` called from `ForkAzurLaneAutoScript.run()` before every
  task. The option is defined in `argument.yaml` (GUI: Event General page; the generator made the rest) and
  read from `config.data`, because EventGeneral is bound to event, raid and coalition tasks only.
  `banner` (default): returns at once, nothing is wrapped or relinked, upstream as is.
  `event_icon`: for a rerun and a coalition live at once (JP 2026-12-03, the sortie menu banner opened the
  rerun and the event icon of page_campaign opened the coalition). The page graph is relinked at runtime
  (page_coalition from page_campaign through `CAMPAIGN_GOTO_EVENT`, page_campaign no longer leads to
  page_event / page_sp) and `disable_raid_on_event` / `disable_event_on_raid` do nothing, so Event and
  Coalition tasks stop disabling each other. Back to `banner` restores the saved upstream links.
  No date in the code: the user switches it back when the overlap ends.
  Tests: `./toolkit/python.exe -m tests.fork.test_fork_coalition_entrance`.

Left out on purpose
- Upstream's emulator restart is not used. With an `emulator-*` serial, `Device.__init__` never raises
  `EmulatorNotRunningError`, `emulator_start_watch()` waits for the `127.0.0.1:*` serial that adb never lists,
  and the BlueStacks5 stop pattern expects quoted arguments that psutil does not return (checked live
  2026-12-04: the argv is `[..\HD-Player.exe, --instance, Pie64]`). A failed emulator is not restarted.
  The only fork restart of the emulator is preventive, every 2 days, in `module/webui/fork_periodic_restart.py`
  (webui.md), with its own argv match and adb boot wait. Also (2026-10-09): `module/webui/emulator_probe.py` judges from the process list whether the
  instance's emulator is running (`Alas.EmulatorInfo.path` executable name, BlueStacks5 `--instance <name>`
  argument; adb is not used because an `emulator-*` entry is only picked up when the adb server starts), and
  `instance_watchdog._emulator_gate()` skips the crash restart and the manual-stop resume while it says off,
  then waits `BOOT_SETTLE_SECONDS` (120 s) after it is back. Budget, grace and the 30 min count are untouched,
  so the start happens on the next tick. Unknown verdicts (no psutil, no EmulatorInfo) keep the old behaviour.
- No handler for the defeat pages inside auto search (upstream combat code).
- No "emulator window not focused" rule for the manual-stop resume (tried, then removed). The user often runs
  auto battles by hand while working in other windows, so an unfocused emulator does not mean nobody plays.

Manual-stop resume, known limits (PC input is the only signal)
- Auto battle started by hand, then the user steps away or only watches a video: no input for 10 min, so Alas
  takes the game over 30 min after the stop.
- The same account played on a phone while the PC sits idle: the resume logs in and kicks the phone session.
- No resume while the PC is used without a 10 min break, or when the idle time can't be read.
- The answer to all three is the aside toggle: switch the resume off before playing by hand or on the phone.

Testing
- `alas.py` `loop()`/`run()` can be driven for real with a fake config/device/checker injected as properties
  on a subclass; `exit(1)` surfaces as `SystemExit`.
- The watchdog can be loaded from a file with stub `module.webui.process_manager` / `module.webui.updater`
  entries in `sys.modules` (plus a stub `module.webui.fork_taskbar_alert`), a fake clock on its `time` name and
  a patched `idle_seconds`. Import `module.logger` AND `module.webui` before the chdir to the scratch directory:
  the package pulls in `deploy/logger.py`, which chdir's to the repo root again on its first import, so a test
  that chdir's before it silently writes its state files into the live `log/` (found 2026-10-09).
- Such scripts must follow hard rule 4 in `CLAUDE.md`.
