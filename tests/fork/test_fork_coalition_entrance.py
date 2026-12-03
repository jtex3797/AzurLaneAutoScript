"""
Unit tests of module/fork_coalition_entrance.py (fork).

Run from the repository root, no pytest needed:
    ./toolkit/python.exe -m tests.fork.test_fork_coalition_entrance

Importing module.* makes module.logger chdir into the repository root, so the
working directory is moved to a fresh temporary directory right after the
imports (CLAUDE.md hard rule 4). Nothing is written and no device is used.
"""
import os
import sys
import tempfile
import traceback

import module.fork_coalition_entrance as fce
from module.campaign.campaign_event import CampaignEvent
from module.ui import page
from module.ui.assets import CAMPAIGN_GOTO_EVENT, CAMPAIGN_MENU_GOTO_EVENT

os.chdir(tempfile.mkdtemp(prefix="alas_fork_coalition_test_"))


class FakeConfig:
    def __init__(self, value=None):
        self.data = {}
        if value is not None:
            self.data = {'EventGeneral': {'EventGeneral': {'CoalitionEntrance': value}}}


class FakeCampaign:
    def __init__(self, value):
        self.config = FakeConfig(value)


UPSTREAM_MENU = list(page.page_campaign_menu.links.items())
UPSTREAM_CAMPAIGN = list(page.page_campaign.links.items())
UPSTREAM_RAID = CampaignEvent.disable_raid_on_event
UPSTREAM_EVENT = CampaignEvent.disable_event_on_raid


def is_upstream_links():
    return list(page.page_campaign_menu.links.items()) == UPSTREAM_MENU \
        and list(page.page_campaign.links.items()) == UPSTREAM_CAMPAIGN


def test_banner_touches_nothing():
    fce.install(FakeConfig())
    fce.install(FakeConfig('banner'))
    assert is_upstream_links()
    assert CampaignEvent.disable_raid_on_event is UPSTREAM_RAID
    assert CampaignEvent.disable_event_on_raid is UPSTREAM_EVENT


def test_event_icon_links():
    fce.install(FakeConfig('event_icon'))
    assert page.page_campaign.links[page.page_coalition] is CAMPAIGN_GOTO_EVENT
    assert page.page_coalition not in page.page_campaign_menu.links
    assert page.page_event not in page.page_campaign.links
    assert page.page_sp not in page.page_campaign.links
    assert page.page_campaign_menu.links[page.page_event] is CAMPAIGN_MENU_GOTO_EVENT
    assert page.page_campaign_menu.links[page.page_sp] is CAMPAIGN_MENU_GOTO_EVENT
    # Path of ui_goto: main -> campaign menu -> campaign -> coalition
    page.Page.init_connection(page.page_coalition)
    assert page.page_campaign.parent is page.page_coalition
    assert page.page_campaign_menu.parent is page.page_campaign
    page.Page.init_connection(page.page_event)
    assert page.page_campaign_menu.parent is page.page_event


def test_event_icon_keeps_both_kinds_of_task():
    calls = []
    # The wrappers call what they wrapped, so swap the functions they hold
    for name in ('disable_raid_on_event', 'disable_event_on_raid'):
        wrapper = getattr(CampaignEvent, name)
        assert wrapper.fork_coalition_entrance
        assert wrapper.__wrapped__ in (UPSTREAM_RAID, UPSTREAM_EVENT)
        assert wrapper(FakeCampaign('event_icon')) is False
    original = fce.keep_both(lambda self: calls.append(self) or 'upstream')
    assert original(FakeCampaign('event_icon')) is False
    assert calls == []
    assert original(FakeCampaign('banner')) == 'upstream'
    assert original(FakeCampaign(None)) == 'upstream'
    assert len(calls) == 2


def test_back_to_banner():
    fce.install(FakeConfig('banner'))
    assert is_upstream_links()
    # Installed twice does not wrap twice
    fce.install(FakeConfig('event_icon'))
    assert CampaignEvent.disable_raid_on_event.__wrapped__ is UPSTREAM_RAID
    fce.install(FakeConfig('banner'))
    assert is_upstream_links()


if __name__ == '__main__':
    failed = 0
    for test in (test_banner_touches_nothing, test_event_icon_links,
                 test_event_icon_keeps_both_kinds_of_task, test_back_to_banner):
        try:
            test()
            print(f'PASS {test.__name__}')
        except Exception:
            failed += 1
            print(f'FAIL {test.__name__}')
            traceback.print_exc()
    print(f'{failed} failed')
    sys.exit(1 if failed else 0)
