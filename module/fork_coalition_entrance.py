"""
Fork: reach the coalition page while a second event owns the sortie menu banner.

JP 2026-12-03 to 2026-12-10: the selective rerun (event_20240815_cn) took CAMPAIGN_MENU_GOTO_EVENT, the banner
upstream uses for page_event, page_sp and page_coalition alike, while coalition_20261124 was still open.
Task Coalition clicked the banner and the back arrow for 14 minutes (168 clicks) until GameTooManyClickError.
Seen live twice that day: the event icon of page_campaign (click area of CAMPAIGN_GOTO_EVENT) opens the
coalition page, the banner opens the rerun.

Until UNTIL (the maintenance that ends both events) install() does two things, once per process:
- Relinks the page graph, no line in module/ui/page.py: page_coalition is reached from page_campaign through
  CAMPAIGN_GOTO_EVENT, and page_campaign no longer leads to page_event / page_sp (that icon is the coalition
  now, a path through it would bounce between the two pages).
- Turns CampaignEvent.disable_raid_on_event / disable_event_on_raid into no-ops. Each switches the other kind
  of task off on the assumption that only one event is live, so Event and Coalition tasks kept disabling
  each other.

The same period needs postpone_locked_event(): the rerun's stages answered "イベント海域が開放されていません" from
its start (a bug the operator acknowledged the same evening; the fix was announced without a time and arrives
as a data update that needs a game restart). Upstream enter_map() clicks the stage 6 times and raises
RequestHumanTakeover, which ends the scheduler. Here that becomes "delay the event tasks, restart the game".

After UNTIL install() and postpone_locked_event() do nothing: delete this file and its two hooks in
module/fork_recovery.py.
For another period with two events, move UNTIL and check in game where the icon and the banner lead.
"""
import functools
from datetime import datetime

from module.logger import logger

UNTIL = datetime(2026, 12, 10, 14, 0)
# Delay of the event tasks after a click on a closed stage
RETRY_MINUTES = 30


def active(now=None):
    """
    Returns:
        bool: If the two events are still live.
    """
    if now is None:
        now = datetime.now()
    return now < UNTIL


def relink():
    """
    page_campaign_menu -> page_campaign -> (event icon) -> page_coalition
    page_campaign_menu -> (banner) -> page_event / page_sp, as upstream
    """
    from module.ui import page
    from module.ui.assets import CAMPAIGN_GOTO_EVENT
    page.page_campaign_menu.links.pop(page.page_coalition, None)
    page.page_campaign.links.pop(page.page_event, None)
    page.page_campaign.links.pop(page.page_sp, None)
    page.page_campaign.links[page.page_coalition] = CAMPAIGN_GOTO_EVENT


def keep_both(original):
    """
    Args:
        original: CampaignEvent.disable_raid_on_event or CampaignEvent.disable_event_on_raid

    Returns:
        callable: Returns False without disabling anything while the two events are live.
    """
    @functools.wraps(original)
    def wrapper(self, *args, **kwargs):
        if active():
            return False
        return original(self, *args, **kwargs)

    wrapper.fork_coalition_entrance = True
    return wrapper


def postpone_locked_event(main, command, error):
    """
    Args:
        main (AzurLaneAutoScript):
        command (str): Such as `event_a`
        error (BaseException): What upstream run() was handling when it called exit(1)

    Returns:
        bool: If an event task gave up on a stage that does not open and this got handled: every enabled
            event task is delayed RETRY_MINUTES and task Restart is called, the fix needs a game restart.
            False for anything else, such as fleets that don't meet the stage (last page is not the stage map).
    """
    if not active():
        return False
    import inflection
    from module.config.config_updater import EVENTS
    from module.exception import RequestHumanTakeover
    if not isinstance(error, RequestHumanTakeover):
        return False
    if command not in [inflection.underscore(task) for task in EVENTS]:
        return False
    from module.ui.page import page_event, page_sp
    image = main.device.image
    if not any(page.check_button.match(image, offset=(30, 30)) for page in (page_event, page_sp)):
        return False

    tasks = [task for task in EVENTS if main.config.is_task_enabled(task)]
    logger.warning(f'Event stage does not open, game restart and retry {tasks} in {RETRY_MINUTES} minutes')
    for task in tasks:
        main.config.task_delay(minute=RETRY_MINUTES, task=task)
    main.config.task_call('Restart')
    return True


def install():
    if not active():
        return
    from module.campaign.campaign_event import CampaignEvent
    if getattr(CampaignEvent.disable_raid_on_event, 'fork_coalition_entrance', False):
        return
    relink()
    CampaignEvent.disable_raid_on_event = keep_both(CampaignEvent.disable_raid_on_event)
    CampaignEvent.disable_event_on_raid = keep_both(CampaignEvent.disable_event_on_raid)
    logger.info('Fork coalition entrance installed')
