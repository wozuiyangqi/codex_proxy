"""Opt-in Chrome test, without model traffic."""

import argparse
import asyncio

import pytest

from swarm.browser import Grant

from .browser_site import test_site


async def smoke(visible=False):
    from swarm.chromium import Chrome

    async with test_site(2) as site, Chrome(visible) as chrome:

        def grant(mode):
            return Grant(
                mode=mode,
                sites=[site.origin],
                actions=["click", "fill", "submit"] if mode == "auto" else [],
            )

        async def active():
            return True

        pages = await asyncio.gather(
            *(chrome.new_page(grant(mode), active) for mode in ["read", "auto"])
        )
        first, second = pages
        data = await asyncio.gather(
            *(p.open(site.origin + "/check/" + str(i)) for i, p in enumerate(pages))
        )
        assert site.peak == 2
        for i, d in enumerate(data):
            assert site.markers[str(i)] in d and site.markers[str(1 - i)] not in d, d
            assert "存储 empty" in d
        assert (await first.screenshot()).startswith(b"\xff\xd8")
        with pytest.raises(ValueError):
            await first.plan(1)
        with pytest.raises(ValueError):
            await second.plan(4)
        with pytest.raises(ValueError):
            await first.open(site.origin.replace("127.0.0.1", "localhost") + "/leak")
        op = await second.plan(2, "hello")
        assert op["action"] == "fill"
        await second.perform(op)
        click = await second.plan(3)
        assert "已展开" in await second.perform(click)
        op = await second.plan(1)
        assert op["action"] == "submit"
        assert "登记完成" in await second.perform(op)
        assert site.posts == [("/done/1", "sample=" + site.markers["1"], "note=hello")], site.posts
        with pytest.raises(ValueError):
            await second.perform(op)
        await first.open(site.origin + "/cross")
        with pytest.raises(ValueError):
            await first.open(site.origin + "/order?operation=delete")
        assert not any("operation=delete" in p for _, p in site.requests)
        if visible:
            await first.call("Page.bringToFront")
        await first.open(site.origin + "/sensitive")
        with pytest.raises(ValueError):
            await first.screenshot()
        with pytest.raises(ValueError):
            await first.open(site.origin + "/jump")
        assert not any(p in ("/leak", "/denied", "/blocked") for _, p in site.requests)
        print(
            "PASS isolated cookies and DOM, real form, click, screenshot, secret field, cross-site and redirect denial",
            site.requests,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--visible", action="store_true")
    asyncio.run(smoke(parser.parse_args().visible))
