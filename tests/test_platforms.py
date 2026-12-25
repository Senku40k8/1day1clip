from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from clipbot import captions
from clipbot.app import App, blacklist_entry, entry_blacklisted, parse_args
from clipbot.browser import PublishResult, WrongAccount
from clipbot.clips import Clip, blacklisted
from clipbot.config import load_config
from clipbot.medal_local import blob_string, is_screenshot_blob, title_from_blob
from clipbot.music import rotation, start_offset
from clipbot.policy import FAILURE_PAUSE_AFTER, SecondaryRules, decide_secondary
from clipbot.state import State

PARIS = ZoneInfo("Europe/Paris")
RULES = SecondaryRules(start_hour=13, end_hour=23, max_posts_per_day=2, min_hours_between_posts=2)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=PARIS)


# --- légendes ---------------------------------------------------------------------
def test_number_is_not_a_hashtag_but_reads_as_one():
    line = captions.first_line(4, "Clean quadra yoru")
    assert line == "1 day 1 clip #\u20604 – Clean quadra yoru"
    assert captions.normalize(line) == "1 day 1 clip #4 – Clean quadra yoru"
    assert not __import__("re").search(r"#\d", line)          # pas de « #4 » collé


def test_caption_has_five_hashtags_hidden_under_blank_lines():
    cap = captions.caption(7, None, ["valorant", "#valorantclips", "valorantmoments", "fps", "fyp", "extra"])
    lines = cap.split("\n")
    assert lines[0] == "1 day 1 clip #\u20607" and lines[1:5] == ["\u2800"] * 4
    assert lines[5] == "#valorant #valorantclips #valorantmoments #fps #fyp"


def test_marker_finds_old_and_new_captions():
    old = "1 day 1 clip #3\n\u2800\n#valorant"
    new = captions.caption(3, "ace", ["valorant"])
    assert captions.marker(3).search(captions.normalize(old))
    assert captions.marker(3).search(captions.normalize(new))
    assert not captions.marker(3).search(captions.normalize(captions.caption(31, None, [])))


@pytest.mark.parametrize("raw, expected", [
    ("Clean quadra yoru", "Clean quadra yoru"),
    ("penta somptueux.mp4", "penta somptueux"),
    ("Untitled", None), ("Untitled Screenshot", None), ("b", None), ("dis", "dis"),
    ("Valorant - Instant Screenshot (Beta)", None), ("MedalTVValorant20250204", None),
    ('"1hp sova"', "1hp sova"), ("", None), (None, None),
])
def test_clean_title(raw, expected):
    assert captions.clean_title(raw) == expected


def test_titles_with_hashtags_or_mentions_are_defused():
    line = captions.first_line(1, "joc jett #1 @someone")
    assert "#\u20601" in line and "@\u2060someone" in line


def test_burnable_strips_emoji():
    assert captions.burnable("🔥4K ace 💀") == "4K ace"


def test_youtube_title_is_limited():
    title = captions.youtube_title(12, "x" * 200)
    assert len(title) <= 100 and title.startswith("1 day 1 clip #\u206012")


# --- métadonnées Medal ---------------------------------------------------------------
def test_blob_titles_are_decoded():
    assert title_from_blob(b"contentTitle\xc7\x11Clean quadra yoru\xb7contentType#15") == "Clean quadra yoru"
    assert title_from_blob(b"contentTitle\xb7a bit laggy\xb7contentType#15") == "a bit laggy"
    assert title_from_blob(b'contentTitle\xc8\x0c\\"1hp sova\\"\xb7contentType#15') == '"1hp sova"'
    assert title_from_blob("contentTitle\x67🔥4K".encode("utf-8").replace(b"\x67", bytes([0x67]))) == "🔥4K"
    assert blob_string(b"contentTitle", b"contentTitle") is None
    assert title_from_blob(None) is None


def test_screenshot_still_detected_with_title_decoder():
    assert is_screenshot_blob(b"contentTitle\x87Untitled\xb7contentType#29")
    assert not is_screenshot_blob(b"contentTitle\x87Untitled\xb7contentType#15")


# --- musique -------------------------------------------------------------------------------
def test_music_rotation_plays_every_track_before_repeating():
    tracks = [f"t{i}" for i in range(20)]
    for cycle in range(3):
        assert sorted(rotation(tracks, cycle * 20 + k) for k in range(20)) == sorted(tracks)
    for n in range(1, 100):
        assert rotation(tracks, n) != rotation(tracks, n - 1)   # jamais deux fois de suite


def test_music_offset_leaves_room_to_finish():
    for n in range(50):
        off = start_offset(n, 120.0, 30.0)
        assert 0 <= off <= 120 - 30 - 3
    assert start_offset(1, 25.0, 30.0) == 0.0


# --- règle de rattrapage (YouTube, Instagram, Facebook) -------------------------------------
def test_catch_up_two_per_day_two_hours_apart():
    assert decide_secondary(at(24, 19), 4, [], RULES).allowed
    assert not decide_secondary(at(24, 12), 4, [], RULES).allowed                 # avant 13h
    assert not decide_secondary(at(24, 23, 30), 4, [], RULES).allowed             # après 23h
    d = decide_secondary(at(24, 19), 4, [at(24, 18)], RULES)
    assert not d.allowed and d.next_eligible == at(24, 20)                        # 2 h d'écart
    assert decide_secondary(at(24, 20, 1), 4, [at(24, 18)], RULES).allowed
    assert not decide_secondary(at(24, 22), 4, [at(24, 14), at(24, 18)], RULES).allowed   # 2 par jour
    assert decide_secondary(at(25, 13), 4, [at(24, 14), at(24, 18)], RULES).allowed
    assert not decide_secondary(at(24, 19), 0, [], RULES).allowed                 # à jour


def test_repeated_failures_pause_the_platform():
    d = decide_secondary(at(24, 19), 2, [], RULES, failures=FAILURE_PAUSE_AFTER, last_failure=at(24, 18))
    assert not d.allowed and d.next_eligible == at(24, 21)
    assert decide_secondary(at(24, 21, 5), 2, [], RULES, failures=3, last_failure=at(24, 18)).allowed
    assert decide_secondary(at(24, 19), 2, [], RULES, failures=2, last_failure=at(24, 18, 59)).allowed


def test_platform_pending_follows_tiktok(tmp_path):
    state = State(tmp_path / "s.json")
    state.data["published"] = [{"number": n, "posted_at": at(20 + n, 14).isoformat()} for n in range(4)]
    assert state.platform_pending("youtube") == [0, 1, 2, 3]
    state.record_platform_post("youtube", 0, at(24, 19), True, "u")
    state.record_platform_skip("youtube", 1, "clip supprimé")
    assert state.platform_pending("youtube") == [2, 3]
    assert state.platform_pending("instagram") == [0, 1, 2, 3]
    assert state.record_failure("instagram", 0, "x") == 1
    assert state.record_failure("instagram", 0, "x") == 2
    assert state.record_failure("instagram", 1, "x") == 1          # autre vidéo : on repart de 1
    state.record_platform_post("instagram", 0, at(24, 19), True)
    assert state.failure("instagram")[0] == 0


def test_submitting_marker_survives_reload_and_prevents_duplicates(tmp_path):
    path = tmp_path / "s.json"
    state = State(path)
    state.data["published"] = [{"number": n, "posted_at": at(20 + n, 14).isoformat()} for n in range(3)]
    assert state.submitting("instagram") is None
    state.mark_submitting("instagram", 1)
    state.save()
    reloaded = State.load(path)                       # le programme s'est arrêté après le clic
    number, when = reloaded.submitting("instagram")
    assert number == 1 and when is not None
    assert reloaded.submitting("facebook") is None
    reloaded.record_platform_post("instagram", 1, when, False)
    assert reloaded.submitting("instagram") is None
    reloaded.record_platform_post("instagram", 1, when, True)        # deuxième enregistrement ignoré
    assert [e["number"] for e in reloaded.platform("instagram")["posted"]] == [1]
    reloaded.record_platform_skip("instagram", 1, "x")                # déjà publiée : pas de « passée »
    assert reloaded.platform("instagram")["skipped"] == []
    assert reloaded.platform_pending("instagram") == [0, 2]


# --- liste noire -------------------------------------------------------------------------------
def test_blacklist_entries_and_matching():
    assert blacklist_entry("https://medal.tv/games/valorant/clips/kmicuztISMSz3CkIi?invite=x") == "kmicuztismsz3ckii"
    assert blacklist_entry("medal:ABC") == "abc"
    assert blacklist_entry("# commentaire") is None and blacklist_entry("  ") is None
    c = Clip(key="medal:kmicuztISMSz3CkIi", recorded_at=at(1, 1), source="online", moment="local:1",
             remote_id="kmicuztISMSz3CkIi")
    assert blacklisted(c, {"kmicuztismsz3ckii"})
    f = Clip(key="file:medaltvvalorant2026", recorded_at=at(1, 1), source="local", moment="file:x",
             path=Path("C:/Medal/MedalTVValorant2026.mp4"))
    assert blacklisted(f, {"medaltvvalorant2026.mp4"}) and not blacklisted(f, {"autre"})


# --- configuration -------------------------------------------------------------------------------
def test_instagram_account_cannot_be_forbidden(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text('{"instagram_account": "@Compte", "instagram_forbidden_accounts": ["compte"]}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(cfg)
    cfg.write_text('{"instagram_account": "@Bon", "instagram_forbidden_accounts": ["@Autre"]}', encoding="utf-8")
    c = load_config(cfg)
    assert c["instagram_account"] == "bon" and c["instagram_forbidden_accounts"] == ["autre"]
    cfg.write_text('{"platforms": ["tiktok", "myspace"]}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(cfg)


def test_old_config_still_loads_and_hashtags_are_validated(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text('{"caption_template": "1 day 1 clip #{n}", "hashtags": {"youtube": "#a #b, c"}}',
                   encoding="utf-8")
    c = load_config(cfg)                                  # ancienne clé : ignorée, pas d'erreur
    assert "caption_template" not in c.data
    assert c["hashtags"]["youtube"] == ["a", "b", "c"]
    assert c["hashtags"]["tiktok"][0] == "valorant"       # les autres plateformes gardent leurs défauts
    cfg.write_text('{"hashtags": ["#x", "y"]}', encoding="utf-8")
    assert load_config(cfg)["hashtags"]["facebook"] == ["x", "y"]
    cfg.write_text('{"hashtags": {"tiktokk": ["x"]}}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(cfg)
    cfg.write_text('{"captoin_template": "x"}', encoding="utf-8")   # vraie faute de frappe : signalée
    with pytest.raises(ValueError):
        load_config(cfg)


# --- réveil du PC ------------------------------------------------------------------------------
def write_cfg(tmp_path, data) -> Path:
    import json
    path = tmp_path / "wake.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_wake_plan_follows_both_daylight_saving_changes(tmp_path):
    from datetime import date

    from clipbot.power import wake_plan, wake_times
    cfg = load_config(write_cfg(tmp_path, {"platforms": ["tiktok"]}))
    assert wake_times(cfg) == [(13, 1)]
    plan = wake_plan(cfg, today=date(2027, 1, 1), local_tz=ZoneInfo("America/Toronto"), years=1)
    hours = [(start.date().isoformat(), end.date().isoformat(), start.strftime("%H:%M")) for start, end in plan]
    assert hours[:5] == [("2027-01-01", "2027-03-13", "07:01"),    # Paris 13h01 = Québec 7h01
                         ("2027-03-14", "2027-03-27", "08:01"),    # heure d'été en Amérique d'abord
                         ("2027-03-28", "2027-10-30", "07:01"),
                         ("2027-10-31", "2027-11-06", "08:01"),    # heure d'hiver en Europe d'abord
                         ("2027-11-07", "2028-01-02", "07:01")]
    every = load_config(write_cfg(tmp_path, {"platforms": ["tiktok", "youtube", "instagram", "facebook"]}))
    assert wake_times(every) == [(13, 1), (15, 45)]                  # 2e vidéo du rattrapage
    long_plan = wake_plan(every, today=date(2027, 1, 1), local_tz=ZoneInfo("America/Toronto"))
    assert len(long_plan) <= 40 and max(end for _, end in long_plan).year >= 2030   # < 48 du Planificateur
    assert len(wake_plan(every, today=date(2027, 1, 1), local_tz=ZoneInfo("America/Toronto"), max_triggers=5)) == 5
    paris = wake_plan(every, today=date(2027, 1, 1), local_tz=ZoneInfo("Europe/Paris"), years=1)
    assert [p[0].strftime("%H:%M") for p in paris] == ["13:01", "15:45"]


# --- corrections après relecture ---------------------------------------------------------------
def test_share_links_keep_the_clip_id():
    link = "https://medal.tv/games/valorant/clips/jCgiv9yAe5Z5JuOrC/d1337kPzAbC?invite=cr-xyz"
    assert blacklist_entry(link) == "jcgiv9yae5z5juorc"
    assert blacklist_entry("https://medal.tv/fr/games/valorant/clips/AbC123/") == "abc123"
    assert blacklist_entry("medal.tv/clip/XyZ/whatever") == "xyz"


def test_blacklist_applies_to_already_published_videos():
    entry = {"number": 1, "keys": ["medal:jD8cuB3HGKpa7TYrS", "local:42"],
             "clips": [{"key": "medal:jD5qg3uyjj4zgcNkm", "medal_id": "jD5qg3uyjj4zgcNkm", "path": None},
                       {"key": "medal:jD8cuB3HGKpa7TYrS", "medal_id": "jD8cuB3HGKpa7TYrS",
                        "path": "C:/Medal/Clips/MedalTVValorant2025.mp4"}]}
    assert entry_blacklisted(entry, {"jd8cub3hgkpa7tyrs"})
    assert entry_blacklisted(entry, {"medaltvvalorant2025.mp4"})
    assert entry_blacklisted(entry, {"42"})
    assert not entry_blacklisted(entry, {"autre"}) and not entry_blacklisted(entry, set())
    assert not entry_blacklisted(None, {"x"})


def test_youtube_description_has_no_angle_brackets():
    d = captions.youtube_description(3, "ace -> clutch <3", ["valorant"])
    assert "<" not in d and ">" not in d and "clutch" in d


def app_for_tests(tmp_path, *argv):
    import json
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "state_file": str(tmp_path / "state.json"), "logs_dir": str(tmp_path / "logs"),
        "temp_dir": str(tmp_path / "temp"), "output_dir": str(tmp_path / "out"),
        "blacklist_file": str(tmp_path / "blacklist.txt"), "notifications": False,
        "platforms": ["tiktok", "youtube", "instagram", "facebook"]}), encoding="utf-8")
    return App(parse_args(["--config", str(cfg), *argv]))


def test_preview_zero_never_publishes(tmp_path):
    assert app_for_tests(tmp_path, "--preview", "0").readonly
    assert app_for_tests(tmp_path, "--preview").readonly
    assert not app_for_tests(tmp_path).readonly
    assert app_for_tests(tmp_path, "--no-publish").test_run


class FakeSession:
    def new_page(self):
        class Page:
            def close(self):
                pass
        return Page()


def test_error_after_final_click_counts_as_sent_whatever_its_type(tmp_path):
    app = app_for_tests(tmp_path)

    def clicked_then_failed(page):
        app.state.mark_submitting("instagram", 2)
        raise WrongAccount("vérification après le clic impossible")

    result = app._publish("instagram", 2, clicked_then_failed, FakeSession())
    assert isinstance(result, PublishResult) and result.posted and not result.confirmed
    assert app.state.failure("instagram")[0] == 0 and not app.notes

    def refused_before_click(page):
        raise WrongAccount("compte actif différent")

    assert app._publish("facebook", 2, refused_before_click, FakeSession()) == 1
    assert app.state.failure("facebook")[0] == 1 and app.notes[0][0] == "error"


def test_render_retries_without_the_title_when_ffmpeg_fails(tmp_path):
    from clipbot.video import RenderError
    app = app_for_tests(tmp_path)
    assert app.cfg["hook_enabled"] is False              # par défaut : pas de titre incrusté
    app.cfg.data["hook_enabled"] = True
    calls = []

    def fake_render(segments, number, guard, title, hook=True):
        calls.append(hook)
        if hook:
            raise RenderError("Stray % near ' headshot'")
        return tmp_path / "video.mp4"

    app._render_segments = fake_render
    assert app._render_robust([], 7, None, "100% headshot") == tmp_path / "video.mp4"
    assert calls == [True, False]
    calls.clear()
    with pytest.raises(RenderError):                       # sans titre : l'erreur remonte
        app._render_robust([], 7, None, None)
    assert calls == [True]
