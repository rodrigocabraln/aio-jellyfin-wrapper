from aio_jellyfin_wrapper.playback import ProgressWriter


class FakeDatabase:
    def __init__(self):
        self.writes = []

    def update_state(self, item_id, **values):
        self.writes.append((item_id, values))
        return values


def test_progress_is_throttled_and_stopped_flushes_latest_position():
    now = [100.0]
    db = FakeDatabase()
    writer = ProgressWriter(db, interval=30, clock=lambda: now[0])

    assert writer.record("movie", "playing", position_ticks=0, completed=False) is False
    assert writer.record("movie", "progress", position_ticks=100, completed=False) is True
    now[0] += 10
    assert writer.record("movie", "progress", position_ticks=200, completed=False) is False
    now[0] += 19
    assert writer.record("movie", "progress", position_ticks=300, completed=False) is False
    now[0] += 1
    assert writer.record("movie", "progress", position_ticks=400, completed=False) is True
    now[0] += 1
    assert writer.record("movie", "progress", position_ticks=500, completed=False) is False

    # Some clients omit PositionTicks from Stopped. The newest throttled value
    # still has to reach SQLite.
    assert writer.record("movie", "stopped", position_ticks=None, completed=False) is True
    assert db.writes == [
        ("movie", {"position_ticks": 100}),
        ("movie", {"position_ticks": 400}),
        ("movie", {"position_ticks": 500, "stopped": True}),
    ]


def test_completion_is_immediate_and_new_session_resets_throttle_window():
    now = [0.0]
    db = FakeDatabase()
    writer = ProgressWriter(db, interval=30, clock=lambda: now[0])

    writer.record("episode", "progress", position_ticks=100, completed=False)
    now[0] += 5
    writer.record("episode", "playing", position_ticks=50, completed=False)
    assert writer.record("episode", "progress", position_ticks=60, completed=False) is True
    now[0] += 1
    assert writer.record("episode", "progress", position_ticks=70, completed=True) is True

    assert db.writes[-1] == (
        "episode", {"played": True, "position_ticks": 0, "stopped": False},
    )


def test_progress_tracker_has_a_hard_memory_bound():
    db = FakeDatabase()
    writer = ProgressWriter(db, max_entries=2)

    writer.record("one", "playing", position_ticks=1, completed=False)
    writer.record("two", "playing", position_ticks=2, completed=False)
    writer.record("three", "playing", position_ticks=3, completed=False)

    assert list(writer._pending) == ["two", "three"]


def test_graceful_shutdown_flushes_only_pending_positions():
    now = [0.0]
    db = FakeDatabase()
    writer = ProgressWriter(db, interval=30, clock=lambda: now[0])

    writer.record("movie", "progress", position_ticks=100, completed=False)
    now[0] += 5
    writer.record("movie", "progress", position_ticks=200, completed=False)
    writer.record("no-position", "playing", position_ticks=None, completed=False)
    writer.flush_all()

    assert db.writes[-1] == ("movie", {"position_ticks": 200})
    assert not writer._pending
