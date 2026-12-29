"""No more than three runs at a time on this computer, whichever command started them."""

import asyncio

from trip_quest.slots import slot


def test_three_at_a_time_and_the_fourth_waits(tmp_path):
    now, most, order = 0, 0, []

    async def work(n):
        nonlocal now, most
        async with slot(tmp_path / "slots", 3, wait=0.01):
            now += 1
            most = max(most, now)
            await asyncio.sleep(0.05)
            order.append(n)
            now -= 1

    async def main():
        await asyncio.gather(*(work(n) for n in range(7)))

    asyncio.run(main())
    assert most == 3 and sorted(order) == list(range(7))


def test_a_slot_is_free_again_after_an_error(tmp_path):
    async def fail():
        async with slot(tmp_path / "slots", 1, wait=0.01):
            raise KeyError

    async def main():
        for _ in range(3):
            try:
                await asyncio.wait_for(fail(), 1)
            except KeyError:
                pass

    asyncio.run(main())
