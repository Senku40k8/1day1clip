from datetime import datetime
from pathlib import Path

from clipbot.clips import Clip, build_queue, pending


def t(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 7, day, hour).astimezone()


def test_edit_replaces_original_and_keeps_original_date():
    original = Clip(key="medal:A", recorded_at=t(6), source="local", moment="file:m1",
                    path=Path("C:/Medal/Clips/Valorant/MedalTVValorant20260706112458839.mp4"), remote_id="A")
    edit = Clip(key="medal:B", recorded_at=t(9), source="local", moment="file:m1", is_edit=True,
                path=Path("C:/Medal/Edits/MedalTVValorant20260706112458839-trim-1.mp4"), remote_id="B")
    q = build_queue([original, edit], prefer_edits=True)
    assert len(q) == 1
    assert q[0].is_edit and q[0].recorded_at == t(6)
    assert {"medal:A", "medal:B"} <= q[0].keys


def test_originals_only_when_prefer_edits_false():
    original = Clip(key="medal:A", recorded_at=t(6), source="local", moment="file:m1")
    edit = Clip(key="medal:B", recorded_at=t(9), source="local", moment="file:m1", is_edit=True)
    assert not build_queue([original, edit], prefer_edits=False)[0].is_edit


def test_local_and_online_copies_are_merged_by_medal_id():
    local = Clip(key="medal:X", recorded_at=t(3), source="local", moment="file:x", remote_id="X",
                 path=Path("C:/Medal/Clips/Valorant/a.mp4"))
    online = Clip(key="medal:X", recorded_at=t(3), source="online", moment="local:x", remote_id="X")
    q = build_queue([online, local])
    assert len(q) == 1 and q[0].source == "local"


def test_queue_is_sorted_oldest_first_and_skips_published():
    clips = [Clip(key=f"medal:{d}", recorded_at=t(d), source="online", moment=f"local:{d}", remote_id=str(d))
             for d in (5, 1, 3)]
    q = build_queue(clips)
    assert [c.remote_id for c in q] == ["1", "3", "5"]
    todo = pending(q, {"medal:1"}, t(1), strict_order=True)
    assert [c.remote_id for c in todo] == ["3", "5"]


def test_strict_order_ignores_clips_older_than_last_published():
    clips = [Clip(key="medal:old", recorded_at=t(1), source="online", moment="local:o", remote_id="old")]
    assert pending(build_queue(clips), set(), t(2), strict_order=True) == []
    assert len(pending(build_queue(clips), set(), t(2), strict_order=False)) == 1


def test_medal_screenshots_are_detected():
    from clipbot.medal_local import is_screenshot_blob
    assert is_screenshot_blob(b"\x00$Valorant - Instant Screenshot (Beta)\x00contentType#29\x00")
    assert is_screenshot_blob(b"\x00contentType#29\x00")
    assert not is_screenshot_blob(b"\x00contentTitle$penta somptueux.mp4\x00contentType#21\x00")
    assert not is_screenshot_blob(b"\x00contentType#15\x00")
    assert not is_screenshot_blob(None)
