import math
from datetime import datetime
from pathlib import Path

from clipbot.clips import Clip, Compilation, Segment, build_queue, pending
from clipbot.config import DEFAULTS
from clipbot.state import State
from clipbot.video import MediaInfo, Source, best_window, build_filter, killfeed_box, plan_trim, wrap_hook


def clip(day: int, rid: str) -> Clip:
    return Clip(key=f"medal:{rid}", recorded_at=datetime(2026, 7, day, 12).astimezone(),
                source="online", moment=f"local:{rid}", remote_id=rid)


def seg(c: Clip, duration: float) -> Segment:
    return Segment(clip=c, path=Path(f"{c.remote_id}.mp4"), duration=duration)


def test_long_clip_is_enough_on_its_own():
    comp = Compilation(10)
    comp.add(seg(clip(1, "a"), 12.0))
    assert comp.complete and len(comp.segments) == 1


def test_short_clips_are_chained_until_min_duration():
    comp = Compilation(10)
    durations = {"a": 2.0, "b": 3.5, "c": 4.0, "d": 30.0}
    for rid in "abcd":
        if comp.complete:
            break
        comp.add(seg(clip(1, rid), durations[rid]))
    assert [s.clip.remote_id for s in comp.segments] == ["a", "b", "c", "d"]
    assert comp.total == 39.5


def test_exactly_min_duration_is_complete():
    comp = Compilation(10)
    comp.add(seg(clip(1, "a"), 4.0))
    assert not comp.complete
    comp.add(seg(clip(2, "b"), 6.0))
    assert comp.complete


def test_same_clip_is_never_used_twice_in_a_video():
    comp = Compilation(10)
    a = clip(1, "a")
    assert comp.add(seg(a, 2.0))
    same_moment = Clip(key="medal:z", recorded_at=a.recorded_at, source="online", moment="local:a")
    assert comp.overlaps(same_moment)
    assert not comp.add(seg(same_moment, 2.0))
    assert len(comp.segments) == 1


def test_all_chained_clips_are_marked_published(tmp_path):
    a, b, c = clip(1, "a"), clip(2, "b"), clip(3, "c")
    state = State(tmp_path / "state.json")
    state.record_publish([seg(a, 3.0), seg(b, 8.0)], datetime(2026, 7, 4, 12).astimezone(),
                         datetime(2026, 7, 4).date(), True, None, "cap")
    assert state.clip_number == 1   # #0 publié, prochain #1
    entry = state.data["published"][0]
    assert [x["medal_id"] for x in entry["clips"]] == ["a", "b"] and entry["duration"] == 11.0
    todo = pending(build_queue([a, b, c]), state.known_keys(), state.last_published_recorded_at(),
                   strict_order=True)
    assert [x.remote_id for x in todo] == ["c"]


def src(info: MediaInfo, start: float = 0.0, duration: float | None = None) -> Source:
    return Source(Path("x.mp4"), info, start, duration)


def test_filter_concatenates_every_input_with_common_fps():
    infos = [MediaInfo(1152, 720, 59.7, 2.0, 2), MediaInfo(1920, 1080, 30.0, 9.5, 0)]
    f = build_filter([src(i) for i in infos], {**DEFAULTS, "video_layout": "blur"}, audio_track=0)
    assert "[0:v:0]" in f and "[1:v:0]" in f
    assert "[0:a:0]" in f and "anullsrc" in f          # 2e clip sans son -> silence
    assert f.count("fps=60") == 2
    assert f.endswith("[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")


def test_fill_layout_covers_the_whole_phone_screen():
    f = build_filter([src(MediaInfo(1920, 1080, 60.0, 12.0, 1))], {**DEFAULTS, "killfeed_overlay": False})
    assert "force_original_aspect_ratio=increase" in f and "crop=1080:1920" in f
    assert "gblur" not in f and "overlay" not in f


def test_killfeed_is_copied_to_the_top_right_in_fill_layout():
    f = build_filter([src(MediaInfo(1728, 1080, 60.0, 12.0, 1))], DEFAULTS)
    assert "alphamerge" in f and "overlay=x=462:y=250" in f
    x, y, w, h = killfeed_box(1728, 1080)
    assert f"crop={w}:{h}:{x}:{y}" in f
    assert x + w <= 1728 and y == 130 and all(v % 2 == 0 for v in (x, y, w, h))
    assert killfeed_box(1080, 1920) is None               # vidéo déjà verticale


def test_trimmed_source_uses_its_own_length():
    f = build_filter([src(MediaInfo(1920, 1080, 60.0, 81.0, 1), 12.5, 60.0)], DEFAULTS)
    assert "atrim=0:60.000" in f and "atrim=0:81" not in f


def test_hook_text_is_drawn_for_three_seconds():
    f = build_filter([src(MediaInfo(1920, 1080, 60.0, 20.0, 1))], DEFAULTS,
                     hook_files=["hook_line0.txt", "hook_line1.txt"], hook_font="hook_font.ttf")
    assert f.count("drawtext=fontfile=hook_font.ttf") == 2
    assert "enable='lt(t,3)'" in f and "[vcat]drawtext" in f and f.rstrip().endswith("[v]")
    # « 100% headshot » : sans expansion=none, FFmpeg lit « % » comme un code et échoue
    assert f.count("expansion=none") == 2


def test_music_is_mixed_after_the_hook():
    f = build_filter([src(MediaInfo(1920, 1080, 60.0, 20.0, 1))], DEFAULTS, music=True, music_gain_value=0.1,
                     hook_files=["hook_line0.txt"], hook_font="f.ttf")
    assert "[1:a:0]" in f and "amix=inputs=2" in f and "[game]" in f
    assert "concat=n=1:v=1:a=1[vcat][game]" in f


def test_trim_plan_only_for_videos_over_the_limit():
    assert plan_trim([30.0], 60) is None
    assert plan_trim([81.11], 60) == (0, 60.0)
    assert plan_trim([5.0, 70.0], 60) == (1, 55.0)
    assert plan_trim([81.0], 0) is None


def test_best_window_prefers_the_loudest_moment_then_the_end():
    quiet, loud = 1.0, 100.0
    energies = [quiet] * 40 + [loud] * 5 + [quiet] * 40
    start = best_window(energies, 10)
    assert start <= 40 and start + 10 >= 45            # la fenêtre contient le pic
    assert best_window([quiet] * 50, 10) == 40           # aucun pic : la fin


def test_hook_wrapping():
    assert wrap_hook("Clean quadra yoru") == ["Clean quadra yoru"]
    lines = wrap_hook("New bundle new agent new clutch on haven")
    assert all(len(line) <= 24 for line in lines) and len(lines) == 2


def test_quiet_medal_audio_is_raised_before_placing_the_music():
    from clipbot.video import plan_gains
    cfg = {**DEFAULTS}
    # clip #0 réel : jeu à -44,5 dB de moyenne, crête -23 dB ; Caves.ogg à -9,4 dB
    game, music = plan_gains([(60.0, -44.5, -23.0)], -9.4, cfg)
    boost = 20 * math.log10(game)
    assert abs(boost - 20.5) < 0.01                        # jeu remonté à -24 dB
    assert -23.0 + boost <= -1.5                           # sans saturer
    assert abs((-9.4 + 20 * math.log10(music)) - (-24.0 - 19)) < 0.01   # musique 19 dB sous le jeu remonté
    # crête déjà haute : la remontée s'arrête à -1,5 dBFS
    game, _ = plan_gains([(10.0, -40.0, -5.0)], None, cfg)
    assert abs(20 * math.log10(game) - 3.5) < 0.01
    # jeu déjà fort ou option coupée : pas de changement
    assert plan_gains([(10.0, -18.0, -1.0)], -10.0, cfg)[0] == 1.0
    assert plan_gains([(10.0, -44.5, -23.0)], None, {**cfg, "game_audio_target_db": 0})[0] == 1.0


def test_game_gain_is_applied_to_every_source():
    info = MediaInfo(1920, 1080, 60.0, 12.0, 1)
    f = build_filter([src(info), src(info)], DEFAULTS, game_gain_value=10.0)
    assert f.count("volume=10.0000[a") == 2
    assert "volume=" not in build_filter([src(info)], DEFAULTS)
