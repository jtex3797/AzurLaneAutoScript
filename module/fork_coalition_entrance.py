"""
Fork: option EventGeneral.CoalitionEntrance, how to reach the coalition page.

Seen live on JP 2026-12-03 (selective rerun event_20240815_cn and coalition_20261124 at once): the banner
CAMPAIGN_MENU_GOTO_EVENT, which upstream uses for page_event, page_sp and page_coalition alike, opened the
rerun. Task Coalition clicked the banner and the back arrow for 14 minutes (168 clicks) until
GameTooManyClickError. The event icon of page_campaign (click area of CAMPAIGN_GOTO_EVENT) opened the coalition.

banner (default): nothing here runs, upstream as is.
event_icon:
- Page graph, no line in module/ui/page.py: page_coalition is reached from page_campaign through
  CAMPAIGN_GOTO_EVENT, and page_campaign no longer leads to page_event / page_sp (that icon is the coalition
  now, a path through it would bounce between the two pages). page_event / page_sp keep the banner.
- CampaignEvent.disable_raid_on_event / disable_event_on_raid do nothing. Each switches the other kind of
  task off on the assumption that only one event is live, so Event and Coalition tasks kept disabling
  each other.

install() is called before every task of the scheduler loop (ForkAzurLaneAutoScript.run()), so a change of
the option applies from the next task. With two events live again, check in game where the icon and the
banner lead before switching.
"""
import functools

from module.config.deep import deep_get
from module.logger import logger

OPTION = 'EventGeneral.EventGeneral.CoalitionEntrance'
# What the page graph is set to, False is upstream
STATE = {'icon': False}
# {Page: dict}, links of upstream, kept to switch back
UPSTREAM_LINKS = {}


def icon_mode(config):
    """
    Read from config.data: EventGeneral is bound to event, raid and coalition tasks only,
    so the bound attribute holds the default in every other task.

    Args:
        config (AzurLaneConfig):

    Returns:
        bool: If the coalition is entered from the event icon of page_campaign.
    """
    return deep_get(config.data, keys=OPTION, default='banner') == 'event_icon'


def set_links(icon):
    """
    Args:
        icon (bool): True for
            page_campaign_menu -> page_campaign -> (event icon) -> page_coalition
            page_campaign_menu -> (banner) -> page_event / page_sp
            False for the links of upstream.
    """
    from module.ui import page
    from module.ui.assets import CAMPAIGN_GOTO_EVENT
    if not UPSTREAM_LINKS:
        for source in (page.page_campaign_menu, page.page_campaign):
            UPSTREAM_LINKS[source] = dict(source.links)
    for source, links in UPSTREAM_LINKS.items():
        source.links.clear()
        source.links.update(links)
    if icon:
        page.page_campaign_menu.links.pop(page.page_coalition, None)
        page.page_campaign.links.pop(page.page_event, None)
        page.page_campaign.links.pop(page.page_sp, None)
        page.page_campaign.links[page.page_coalition] = CAMPAIGN_GOTO_EVENT


def keep_both(original):
    """
    Args:
        original: CampaignEvent.disable_raid_on_event or CampaignEvent.disable_event_on_raid

    Returns:
        callable: Returns False without disabling anything while the option is event_icon.
    """
    @functools.wraps(original)
    def wrapper(self, *args, **kwargs):
        if icon_mode(self.config):
            return False
        return original(self, *args, **kwargs)

    wrapper.fork_coalition_entrance = True
    return wrapper


def install(config):
    """
    Args:
        config (AzurLaneConfig):
    """
    icon = icon_mode(config)
    if icon == STATE['icon']:
        return
    from module.campaign.campaign_event import CampaignEvent
    if not getattr(CampaignEvent.disable_raid_on_event, 'fork_coalition_entrance', False):
        CampaignEvent.disable_raid_on_event = keep_both(CampaignEvent.disable_raid_on_event)
        CampaignEvent.disable_event_on_raid = keep_both(CampaignEvent.disable_event_on_raid)
    set_links(icon)
    STATE['icon'] = icon
    logger.info(f'Coalition entrance: {"event icon of page_campaign" if icon else "banner, as upstream"}')
