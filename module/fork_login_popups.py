"""
Fork patch for two pages the game opens by itself after login, installed at runtime, no line in upstream files.

Seen live on JP 2026-12-03 (selective rerun "軽量化復刻", 12/3 - 12/10):
- After login the game opens the rerun event select page. Upstream dismisses it in UI.ui_additional()
  (RERUN_SELECT_CHECK -> SHOP_BACK_ARROW, 2026-10-09) but LoginHandler._handle_app_login() has no handler and
  GOTO_MAIN does not match the white home button of that page, so the login waits 180s, raises GameStuckError
  and task Restart gives up after 3 rounds.
- The back arrow of that page can land on a notebook-style event list ("イベント一覧") that matches neither
  EVENT_LIST_CHECK nor any page, so a start from there ends in GamePageUnknownError.

Both callers ask `self.handle_popup_confirm(name)` once per loop, `name` is 'LOGIN' in the login loop and
'UI_ADDITIONAL' in ui_additional(). InfoHandler.handle_popup_confirm is wrapped once per process and the two
pages are handled before the upstream popup check, only for those two names.

Installed by ForkAzurLaneAutoScript.run() and maintenance_probe(), so the scheduler loop only. GUI single
functions and `python alas.py` run upstream's code.
Remove this file, its asset folder and its calls in module/fork_recovery.py once upstream handles both pages
in the login loop.
"""
import functools

from module.logger import logger

NAMES = ('LOGIN', 'UI_ADDITIONAL')
INTERVAL = 3


def load_buttons():
    """
    Assets are imported on first use: Button fixes the server path at import and the default server is `cn`.

    Returns:
        tuple[Button]: RERUN_SELECT_CHECK, SHOP_BACK_ARROW, EVENT_LIST_NOTE_BACK
    """
    if load_buttons.cache is None:
        from module.base.button import Button
        from module.ui.assets import SHOP_BACK_ARROW
        from module.ui_white.assets import RERUN_SELECT_CHECK
        area = (30, 30, 102, 64)
        note_back = Button(
            area=area, color=(135, 203, 222), button=area,
            file='./assets/jp/fork_login/EVENT_LIST_NOTE_BACK.png')
        load_buttons.cache = (RERUN_SELECT_CHECK, SHOP_BACK_ARROW, note_back)
    return load_buttons.cache


load_buttons.cache = None


def find_login_page(main, name):
    """
    Detection only, the click is left to the caller so GameTooManyClickError and the like are never caught here.

    Args:
        main (InfoHandler): Has a fresh screenshot.
        name (str): 'LOGIN' or 'UI_ADDITIONAL'

    Returns:
        tuple[Button, Button]: (page check, button to click), or None if neither page is shown.
    """
    rerun_check, rerun_back, note_back = load_buttons()
    # ui_additional() has its own handler for the rerun select page
    if name == 'LOGIN' and main.appear(rerun_check, offset=(30, 30), interval=INTERVAL):
        return rerun_check, rerun_back
    if main.appear(note_back, offset=(30, 30), interval=INTERVAL):
        return note_back, note_back
    return None


def with_login_pages(original):
    """
    Args:
        original: InfoHandler.handle_popup_confirm from upstream.

    Returns:
        Wrapped handle_popup_confirm.
    """

    @functools.wraps(original)
    def handle_popup_confirm(self, name='', *args, **kwargs):
        if name in NAMES:
            try:
                found = find_login_page(self, name)
            except Exception as e:
                # Never let the detection of the fork patch break upstream's popup handling
                logger.warning(f'Login additional failed: {e!r}')
                found = None
            if found is not None:
                check, button = found
                logger.info(f'{name} additional: {check} -> {button}')
                # Outside the try: click records must raise GameTooManyClickError as usual
                self.device.click(button)
                return True
        return original(self, name, *args, **kwargs)

    handle_popup_confirm.fork_login_popups = True
    return handle_popup_confirm


def install():
    """
    Wrap InfoHandler.handle_popup_confirm once per process.
    Call it after the config is loaded, module.handler.info_handler imports assets.
    """
    from module.handler.info_handler import InfoHandler
    if getattr(InfoHandler.handle_popup_confirm, 'fork_login_popups', False):
        return
    InfoHandler.handle_popup_confirm = with_login_pages(InfoHandler.handle_popup_confirm)
    logger.info('Fork login popups installed')
