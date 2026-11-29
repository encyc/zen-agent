"""The keep-awake poller: hold while any slot runs, release when none does."""

from types import SimpleNamespace

from zenagent.cli.rpc.power_watch import PowerWatcher


class FakeKeep:
    """A KeepAwake stand-in counting hold/release transitions."""

    def __init__(self) -> None:
        self.holds = 0
        self.releases = 0

    @property
    def held(self) -> bool:
        return self.holds > self.releases

    def hold(self) -> None:
        self.holds += 1

    def release(self) -> None:
        self.releases += 1


def _host_with_busy(busy: bool):
    slots = {
        "a": SimpleNamespace(busy=busy),
        "b": SimpleNamespace(busy=False),
    }
    return SimpleNamespace(_slots=slots)


def test_poll_holds_while_any_slot_is_busy_and_releases_after():
    keeper = FakeKeep()
    watcher = PowerWatcher(_host_with_busy(busy=False), keep_awake=keeper)
    watcher.poll()
    assert keeper.holds == 0  # nothing running: no assertion to take
    watcher._host = _host_with_busy(busy=True)
    watcher.poll()
    assert keeper.holds == 1
    watcher.poll()  # still busy: hold is idempotent
    assert keeper.holds == 1
    watcher._host = _host_with_busy(busy=False)
    watcher.poll()
    assert keeper.releases == 1
    watcher.poll()  # already released
    assert keeper.releases == 1


def test_poll_respects_a_disabled_preference():
    keeper = FakeKeep()
    watcher = PowerWatcher(
        _host_with_busy(busy=True),
        keep_awake=keeper,
        enabled=lambda: False,
    )
    watcher.poll()
    assert keeper.holds == 0  # the user asked the machine to sleep: never hold
    watcher.poll()
    assert keeper.releases == 0
    # A hold that predates the preference change is dropped on the next poll.
    keeper.holds = 1
    watcher.poll()
    assert keeper.releases == 1
