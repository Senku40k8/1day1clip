from dataclasses import dataclass, field
from datetime import date, datetime

from clipbot.policy import Rules, decide, in_window, publishing_day

R = Rules()  # 12h -> 1h, 8 h mini, 2 posts/jour max, rattrapage 2 jours


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute).astimezone()


@dataclass
class FakeState:
    clip_number: int = 1
    anchor: tuple | None = None
    last_post_at: datetime | None = None
    posted_times: list = field(default_factory=list)

    def post(self, t: datetime, rules=R):
        if self.anchor is None:
            self.anchor = (publishing_day(t, rules), self.clip_number)
        self.clip_number += 1
        self.last_post_at = t
        self.posted_times.append(t)


def test_window_bounds():
    assert in_window(at(21, 12), R)
    assert in_window(at(22, 0, 59), R)
    assert not in_window(at(22, 1), R)
    assert not in_window(at(22, 8), R)
    assert not in_window(at(22, 11, 59), R)


def test_publishing_day_rolls_over_at_window_end():
    assert publishing_day(at(22, 0, 30), R) == date(2026, 12, 21)
    assert publishing_day(at(22, 1, 0), R) == date(2026, 12, 22)
    assert publishing_day(at(22, 10, 0), R) == date(2026, 12, 22)


def test_first_run_posts_then_one_per_day():
    s = FakeState()
    assert decide(at(21, 12), s, R).allowed
    s.post(at(21, 12))
    d = decide(at(21, 13), s, R)
    assert not d.allowed and "déjà publié" in d.reason
    assert decide(at(22, 12), s, R).allowed


def test_outside_window_refused_unless_forced():
    s = FakeState()
    assert not decide(at(22, 3), s, R).allowed
    assert decide(at(22, 3), s, R, force=True).allowed


def test_missed_day_catch_up_with_8h_gap():
    s = FakeState()
    s.post(at(20, 12))                  # jour 1 publié
    # le 21 : Valorant toute la journée, rien publié
    d = decide(at(22, 12), s, R)       # le 22 : 2 clips dus
    assert d.allowed and d.owed == 2
    s.post(at(22, 12))
    d = decide(at(22, 15), s, R)       # trop tôt : 8 h mini
    assert not d.allowed and "délai" in d.reason
    assert d.next_eligible == at(22, 20)
    assert decide(at(22, 20), s, R).allowed
    s.post(at(22, 20))
    assert not decide(at(22, 23), s, R).allowed   # à jour


def test_late_catch_up_pushes_next_post_to_tomorrow():
    s = FakeState()
    s.post(at(20, 12))
    s.post(at(22, 19))                 # rattrapage tardif du 21, posté le 22 à 19h
    d = decide(at(22, 23), s, R)       # 19h + 8h = 3h -> hors fenêtre
    assert not d.allowed
    assert d.next_eligible == at(23, 12)
    d = decide(at(23, 12), s, R)       # le 23 : clip du 22 + clip du 23 dus
    assert d.allowed and d.owed == 2


def test_never_more_than_max_posts_per_day():
    s = FakeState()
    s.post(at(10, 12))                 # longue absence ensuite
    s.post(at(21, 12))
    s.post(at(21, 20))
    d = decide(at(22, 0, 30), s, R)    # toujours le jour du 21, déjà 2 posts
    assert not d.allowed


def test_long_absence_catch_up_is_capped():
    s = FakeState()
    s.post(at(1, 12))
    d = decide(at(21, 12), s, R)
    assert d.allowed and d.owed == R.max_catch_up_days + 1
    assert d.new_anchor == (date(2026, 12, 21), s.clip_number + R.max_catch_up_days)


def test_force_morning_post_counts_for_today():
    s = FakeState()
    s.post(at(21, 10))                 # --force à 10h le 21
    assert not decide(at(21, 12), s, R).allowed


def test_paris_window_13_to_23_seen_from_a_pc_in_eastern_time():
    from zoneinfo import ZoneInfo
    paris = Rules(start_hour=13, end_hour=23)
    tz = ZoneInfo("Europe/Paris")
    pc = ZoneInfo("America/Toronto")
    # 07:00 à Toronto = 13:00 à Paris (hiver) : la fenêtre ouvre
    assert in_window(datetime(2026, 12, 21, 7, tzinfo=pc).astimezone(tz), paris)
    assert not in_window(datetime(2026, 12, 21, 6, 59, tzinfo=pc).astimezone(tz), paris)
    # 17:00 à Toronto = 23:00 à Paris : fermé
    assert not in_window(datetime(2026, 12, 21, 17, tzinfo=pc).astimezone(tz), paris)
    # le jour de publication bascule à 23h
    assert publishing_day(datetime(2026, 12, 21, 22, 59, tzinfo=tz), paris) == date(2026, 12, 21)
    assert publishing_day(datetime(2026, 12, 21, 23, 0, tzinfo=tz), paris) == date(2026, 12, 22)


def test_first_clip_is_number_zero_then_one_next_day():
    from zoneinfo import ZoneInfo
    paris = Rules(start_hour=13, end_hour=23)
    tz = ZoneInfo("Europe/Paris")
    s = FakeState(clip_number=0)
    d = decide(datetime(2026, 12, 21, 21, 10, tzinfo=tz), s, paris)
    assert d.allowed
    s.post(datetime(2026, 12, 21, 21, 10, tzinfo=tz), paris)
    assert not decide(datetime(2026, 12, 21, 22, 30, tzinfo=tz), s, paris).allowed
    nxt = decide(datetime(2026, 12, 22, 13, 0, tzinfo=tz), s, paris)
    assert nxt.allowed and s.clip_number == 1
