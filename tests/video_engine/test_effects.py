"""Deterministic FFmpeg rendering of validated slow-motion and fade effects.

Acceptance math: each 1s half-speed window adds 1s of output; each 0.3s
crossfade overlap deducts 0.3s; durations and A/V sync are verified with
ffprobe and a full decode.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from contracts.models import EditPlan, Event, SlowMotion, Transition
from video_engine.highlights import build_clips, render_highlights
from video_engine.media import probe

pytestmark = pytest.mark.skipif(
    not shutil.which('ffmpeg') or not shutil.which('ffprobe'),
    reason='requires FFmpeg and FFprobe on PATH',
)


def make_source(path, duration=12, audio=True):
    command = ['ffmpeg', '-v', 'error', '-n', '-f', 'lavfi', '-i',
               f'testsrc2=s=160x120:r=25:d={duration}']
    if audio:
        command += ['-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}']
    command += ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(path)]
    subprocess.run(command, check=True, capture_output=True, timeout=60)


def streams(path):
    data = probe(path, count_frames=True)
    return {stream['codec_type']: stream for stream in data.get('streams', [])}


def event(identifier, time):
    return Event(id=identifier, time=time, label='made')


def two_clip_plan(**effects):
    """Events at 4s and 10s become source intervals [1,5) and [7,11): 4s each."""
    fields = dict(before_seconds=3, after_seconds=1)
    fields.update(effects)
    return EditPlan(**fields)


@pytest.fixture(scope='module')
def source(tmp_path_factory):
    path = tmp_path_factory.mktemp('effects') / 'source.mp4'
    make_source(path)
    return path


@pytest.fixture(scope='module')
def silent(tmp_path_factory):
    path = tmp_path_factory.mktemp('effects-silent') / 'silent.mp4'
    make_source(path, audio=False)
    return path


def test_each_slow_second_adds_one_and_fade_deducts_overlap(tmp_path, source):
    events = [event('first', 4), event('second', 10)]
    base = render_highlights(source, events, two_clip_plan(), tmp_path / 'base.mp4')
    slowed = render_highlights(source, events, two_clip_plan(slow_motion=SlowMotion()),
                               tmp_path / 'slowed.mp4')
    faded = render_highlights(source, events,
                              two_clip_plan(slow_motion=SlowMotion(), transition=Transition()),
                              tmp_path / 'faded.mp4')
    assert base.duration_seconds == pytest.approx(8, abs=.2)
    # Two 1s source windows at 0.5x each become 2s: exactly +1s per clip.
    assert slowed.duration_seconds == pytest.approx(10, abs=.25)
    # One 0.3s crossfade overlap is deducted exactly once.
    assert faded.duration_seconds == pytest.approx(9.7, abs=.25)
    assert slowed.duration_seconds - base.duration_seconds == pytest.approx(2, abs=.1)
    assert slowed.duration_seconds - faded.duration_seconds == pytest.approx(.3, abs=.1)
    info = streams(tmp_path / 'faded.mp4')
    video, audio = info['video'], info['audio']
    assert video['codec_name'] == 'h264' and video['pix_fmt'] == 'yuv420p'
    assert int(video['nb_read_frames']) == pytest.approx(9.7 * 25, abs=2)
    assert audio['codec_name'] == 'aac'
    # Original audio is stretched in sync: same output duration as video.
    assert float(audio['duration']) == pytest.approx(float(video['duration']), abs=.2)
    subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(tmp_path / 'faded.mp4'),
                    '-f', 'null', '-'], check=True, capture_output=True, timeout=30)


def test_slow_motion_targets_only_specified_events(tmp_path, source):
    events = [event('first', 4), event('second', 10)]
    plan = two_clip_plan(slow_motion=SlowMotion(event_ids=['second']))
    clips, ids = build_clips(events, plan, 12)
    assert clips[0]['slow'] == []
    assert clips[1]['slow'] == [(9.0, 10.0)]
    result = render_highlights(source, events, plan, tmp_path / 'out.mp4')
    assert result.duration_seconds == pytest.approx(9, abs=.25)  # 4 + (4+1)


def test_slow_window_clips_to_source_boundary(tmp_path, source):
    plan = two_clip_plan(slow_motion=SlowMotion())
    clips, ids = build_clips([event('early', .4)], plan, 12)
    # Interval [max(0,-2.6), 1.4) = [0,1.4); window [max(0,-.6), .4) = [0,.4):
    # clipped to the source boundary at 0, never extending past the goal.
    assert clips[0]['slow'] == [(0.0, .4)]
    result = render_highlights(source, [event('early', .4)], plan, tmp_path / 'out.mp4')
    assert result.duration_seconds == pytest.approx(1.8, abs=.25)  # 1.4 + 0.4


def test_no_audio_track_renders_with_effects(tmp_path, silent):
    result = render_highlights(silent, [event('first', 4), event('second', 10)],
        two_clip_plan(slow_motion=SlowMotion(), transition=Transition()),
        tmp_path / 'out.mp4')
    assert result.duration_seconds == pytest.approx(9.7, abs=.25)
    assert 'audio' not in streams(tmp_path / 'out.mp4')


def test_single_clip_skips_transition_and_effects_can_be_removed(tmp_path, source):
    events = [event('only', 4)]
    with_effects = two_clip_plan(slow_motion=SlowMotion(), transition=Transition())
    result = render_highlights(source, events, with_effects, tmp_path / 'single.mp4')
    # Interval [1,5) → 4s; window [3,4) adds 1s; a single clip gets no fade.
    assert result.duration_seconds == pytest.approx(5, abs=.25)
    removed = render_highlights(source, events, two_clip_plan(), tmp_path / 'removed.mp4')
    assert removed.duration_seconds == pytest.approx(4, abs=.2)


def test_invalid_ranges_and_short_transitions_are_rejected(tmp_path, source):
    # before=0 leaves no pre-goal region for the fixed [t-1,t) window.
    with pytest.raises(ValueError, match='慢动作'):
        render_highlights(source, [event('one', 4)],
            two_clip_plan(before_seconds=0, slow_motion=SlowMotion()),
            tmp_path / 'none.mp4')
    # A 0.3s fade over 0.2s clips is too long and is rejected with an explanation.
    tiny = EditPlan(before_seconds=.1, after_seconds=.1, transition=Transition())
    with pytest.raises(ValueError, match='转场'):
        render_highlights(source, [event('one', 1), event('two', 3)], tiny, tmp_path / 'tiny.mp4')
    assert not (tmp_path / 'none.mp4').exists()
    assert not (tmp_path / 'tiny.mp4').exists()


def test_merged_intervals_merge_overlapping_slow_windows(tmp_path, source):
    events = [event('first', 5), event('second', 5.4)]
    plan = two_clip_plan(slow_motion=SlowMotion())
    clips, ids = build_clips(events, plan, 12)
    # Intervals [2,6.4) merge; windows [4,5) and [4.4,5.4) merge into [4,5.4).
    assert clips[0]['start'] == pytest.approx(2)
    assert clips[0]['end'] == pytest.approx(6.4)
    assert len(clips[0]['slow']) == 1
    assert clips[0]['slow'][0][0] == pytest.approx(4.0)
    assert clips[0]['slow'][0][1] == pytest.approx(5.4)
    result = render_highlights(source, events, plan, tmp_path / 'out.mp4')
    assert result.duration_seconds == pytest.approx(5.8, abs=.25)  # 4.4 + 1.4


@pytest.mark.parametrize('kind', [
    'fade','dissolve','fadeblack','fadewhite','wipeleft','wiperight','wipeup','wipedown',
    'slideleft','slideright','slideup','slidedown','circleopen','circleclose','pixelize','zoomin'
])
def test_custom_uniform_transitions_render_with_expected_duration(tmp_path, source, kind):
    path=tmp_path/(kind+'.mp4')
    result=render_highlights(source,[event('first',4),event('second',10)],
        two_clip_plan(transition=Transition(kind=kind,duration_seconds=.8)),path)
    assert result.duration_seconds == pytest.approx(7.2,abs=.2)
    info=streams(path)
    assert float(info['audio']['duration']) == pytest.approx(float(info['video']['duration']),abs=.2)
    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(path),'-f','null','-'],
        check=True,capture_output=True,timeout=30)
