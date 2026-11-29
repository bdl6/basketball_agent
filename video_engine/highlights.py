from contracts.models import highlight_eligible
"""Render verified, chronological highlights from the original source.

Effects are deterministic FFmpeg renderings of validated plan models; the
model never emits commands. The renderer keeps source time and output time
separate: slow-motion windows are clipped in source time, projected into
output seconds, and only then are xfade/acrossfade offsets computed.
"""
from collections.abc import Sequence
import math
import os
from pathlib import Path
import subprocess
import uuid

from video_engine.media import inspect_video, probe
from contracts.models import EditPlan, Event, RenderResult


def build_intervals(events: Sequence[Event], plan: EditPlan, duration: float) -> tuple[list[tuple[float, float]], list[str]]:
    """Select events before merging clips, so event ordinals remain independent."""
    plan = EditPlan.model_validate(plan.model_dump())
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('原视频时长无效')
    if len({event.id for event in events}) != len(events):
        raise ValueError('事件 ID 重复')
    if any(not math.isfinite(event.time) or not 0 <= event.time <= duration for event in events):
        raise ValueError('事件时间超出原视频范围')
    selected = sorted((event for event in events if highlight_eligible(event)
                       and event.id not in plan.excluded_event_ids), key=lambda event: (event.time, event.id))
    if not selected:
        raise ValueError('没有可剪辑的可靠进球')
    intervals = []
    for event in selected:
        start, end = max(0, event.time - plan.before_seconds), min(duration, event.time + plan.after_seconds)
        if end <= start:
            raise ValueError('剪辑区间为空，请增加进球前后保留时长')
        if intervals and start <= intervals[-1][1]:
            intervals[-1] = (intervals[-1][0], max(intervals[-1][1], end))
        else:
            intervals.append((start, end))
    return intervals, [event.id for event in selected]


def _run(command: list[str]) -> None:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                                   errors='replace', timeout=1800)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError('视频剪辑超时') from error
    if completed.returncode:
        raise RuntimeError(f'FFmpeg 视频剪辑或校验失败: {completed.stderr[-2000:]}')


def _native_path(path: Path) -> Path:
    """Use extended Windows paths for filesystem calls beyond MAX_PATH."""
    if os.name != 'nt':
        return path
    text = path.as_posix()
    if text.startswith('//?/'):
        return path
    if text.startswith('//'):
        return Path('//?/UNC/' + text[2:])
    return Path('//?/' + text)


def _merge(segments: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged = []
    for start, end in sorted(segments):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def build_clips(events: Sequence[Event], plan: EditPlan, duration: float) -> tuple[list[dict], list[str]]:
    """Selected events become source intervals, each carrying slow-motion windows.

    Slow windows are the fixed [t-1, t) ranges in source time, clipped to
    source and clip boundaries, merged when they touch or overlap.
    """
    intervals, event_ids = build_intervals(events, plan, duration)
    selected = [event for event in sorted(events, key=lambda e: (e.time, e.id))
                if highlight_eligible(event) and event.id not in plan.excluded_event_ids]
    slow = plan.slow_motion
    targets = None if slow is None else (slow.event_ids or [event.id for event in selected])
    clips = []
    for start, end in intervals:
        windows = []
        if targets is not None:
            for event in selected:
                if event.id not in targets:
                    continue
                begin = max(start, event.time - 1)
                finish = min(end, event.time)
                if finish > begin:
                    windows.append((begin, finish))
        clips.append({'start': start, 'end': end, 'slow': _merge(windows)})
    return clips, event_ids


def clip_pieces(clip: dict, factor: float) -> list[tuple[float, float, float]]:
    """Split one source interval into (start, end, speed) pieces covering it."""
    pieces = []
    cursor = clip['start']
    for begin, finish in clip['slow']:
        if begin > cursor:
            pieces.append((cursor, begin, 1.0))
        pieces.append((begin, finish, factor))
        cursor = finish
    if cursor < clip['end']:
        pieces.append((cursor, clip['end'], 1.0))
    return pieces


def clip_out_length(clip: dict, factor: float) -> float:
    """Project one clip from source seconds into output seconds."""
    slow = sum(finish - begin for begin, finish in clip['slow'])
    return (clip['end'] - clip['start']) + slow * (1 / factor - 1)


def output_duration(clips: list[dict], transition, factor: float) -> float:
    """Total output seconds: clip outputs minus each transition overlap."""
    total = sum(clip_out_length(clip, factor) for clip in clips)
    if transition and len(clips) >= 2:
        total -= (len(clips) - 1) * transition.duration_seconds
    return total


def render_highlights(video_path: Path, events: Sequence[Event], plan: EditPlan, output_path: Path) -> RenderResult:
    video_path, output_path = Path(video_path).resolve(), Path(output_path).resolve()
    if video_path == output_path:
        raise ValueError('输出不能覆盖原视频')
    if _native_path(output_path).exists():
        raise FileExistsError(f'输出已存在: {output_path}')
    meta = inspect_video(video_path)
    plan = EditPlan.model_validate(plan.model_dump())
    clips, event_ids = build_clips(events, plan, meta['duration'])
    factor = plan.slow_motion.factor if plan.slow_motion else 0.5
    if plan.slow_motion and not any(clip['slow'] for clip in clips):
        raise ValueError('保留区间不含进球前1秒，无法应用慢动作，请先增加进球前保留时长')
    if plan.transition and len(clips) >= 2:
        transition = plan.transition.duration_seconds
        for index, clip in enumerate(clips, 1):
            if clip_out_length(clip, factor) <= transition:
                raise ValueError(f'第{index}个片段过短，无法应用{transition:g}秒转场，请增加片段时长或移除转场')
    expected = output_duration(clips, plan.transition, factor)
    _native_path(output_path.parent).mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f'.{output_path.stem}-{uuid.uuid4().hex}.tmp.mp4')
    filters = []
    offset = meta.get('video_start', 0) - meta.get('audio_start', 0)
    # Source event time starts at the first video frame. Align audio once to that origin.
    audio_origin = (f'asetpts=PTS-STARTPTS,atrim=start={max(0, offset):.9f},asetpts=PTS-STARTPTS,'
                    f'adelay={max(0, -offset) * 1000:.6f}:all=1,apad')
    fps = meta['fps']
    video_labels, audio_labels = [], []
    for index, clip in enumerate(clips):
        pieces = clip_pieces(clip, factor)
        vlabels, alabels = [], []
        for piece_index, (start, end, speed) in enumerate(pieces):
            vlabels.append(f'[p{index}_{piece_index}]')
            filters.append(f'[0:v:0]setpts=PTS-STARTPTS,trim=start={start:.9f}:end={end:.9f},'
                           f'setpts=(PTS-STARTPTS)/{speed:g}[p{index}_{piece_index}]')
            if meta['has_audio']:
                alabels.append(f'[q{index}_{piece_index}]')
                # atempo keeps pitch while stretching duration in sync with video.
                chain = (f'[0:a:0]{audio_origin},atrim=start={start:.9f}:end={end:.9f},'
                         f'asetpts=PTS-STARTPTS')
                if speed != 1:
                    chain += f',atempo={speed:g}'
                chain += f'[q{index}_{piece_index}]'
                filters.append(chain)
        filters.append(''.join(vlabels) + f'concat=n={len(pieces)}:v=1:a=0[c{index}]')
        # One resolution, framerate and timebase across all clips (fps resets
        # the timebase to 1/fps), so concat and xfade inputs stay compatible.
        filters.append(f'[c{index}]pad=ceil(iw/2)*2:ceil(ih/2)*2,setsar=1,'
                       f'format=yuv420p,fps={fps:g}[v{index}]')
        video_labels.append(f'[v{index}]')
        if meta['has_audio']:
            filters.append(''.join(alabels) + f'concat=n={len(pieces)}:v=0:a=1[a{index}]')
            audio_labels.append(f'[a{index}]')
    transition = plan.transition
    if transition and len(clips) >= 2:
        # After per-clip speed changes, the overlap starts d seconds before the
        # end of the accumulated output, so each fade deducts exactly d.
        duration = transition.duration_seconds
        cumulative = clip_out_length(clips[0], factor)
        chain = '[v0]'
        for index in range(1, len(clips)):
            offset = cumulative - duration
            label = f'x{index}' if index < len(clips) - 1 else 'video'
            filters.append(f'{chain}[v{index}]xfade=transition={transition.kind}:duration={duration:.6f}:offset={offset:.6f}[{label}]')
            chain = f'[{label}]'
            cumulative += clip_out_length(clips[index], factor) - duration
    else:
        # A single clip (or no transition) concatenates without any fade.
        filters.append(''.join(video_labels) + f"concat=n={len(clips)}:v=1:a=0[video]")
    if meta['has_audio']:
        if transition and len(clips) >= 2:
            chain = '[a0]'
            for index in range(1, len(clips)):
                label = f'y{index}' if index < len(clips) - 1 else 'audio'
                filters.append(f'{chain}[a{index}]acrossfade=d={duration:.6f}:c1=tri:c2=tri[{label}]')
                chain = f'[{label}]'
        else:
            filters.append(''.join(audio_labels) + f"concat=n={len(clips)}:v=0:a=1[audio]")
    command = ['ffmpeg', '-hide_banner', '-v', 'error', '-n', '-i', str(video_path),
               '-filter_complex', ';'.join(filters), '-map', '[video]']
    if meta['has_audio']:
        command += ['-map', '[audio]', '-c:a', 'aac']
    command += ['-c:v', 'libx264', '-preset', 'fast', '-crf', '20', '-pix_fmt', 'yuv420p',
                '-movflags', '+faststart', '-map_metadata', '-1', str(temporary)]
    try:
        _run(command)
        data = probe(temporary, count_frames=True)
        video = next((stream for stream in data.get('streams', []) if stream['codec_type'] == 'video'), None)
        audio = next((stream for stream in data.get('streams', []) if stream['codec_type'] == 'audio'), None)
        pieces_total = sum(len(clip_pieces(clip, factor)) for clip in clips)
        tolerance = max(.25, (pieces_total + len(clips) + 1) / meta['fps'])
        if (video is None or video.get('codec_name') != 'h264' or video.get('pix_fmt') != 'yuv420p'
                or int(video.get('nb_read_frames', 0)) <= 0
                or abs(float(video.get('duration', 0)) - expected) > tolerance):
            raise RuntimeError('导出视频编码、帧数或时长校验失败')
        if meta['has_audio'] and (audio is None or audio.get('codec_name') != 'aac'
                                 or abs(float(audio.get('duration', 0)) - expected) > tolerance):
            raise RuntimeError('导出视频音频校验失败')
        _run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(temporary), '-f', 'null', '-'])
        # Same-directory hard link publishes a verified file atomically and refuses overwrite.
        os.link(_native_path(temporary), _native_path(output_path))
        return RenderResult(path=str(output_path), duration_seconds=float(video['duration']), event_ids=event_ids)
    finally:
        _native_path(temporary).unlink(missing_ok=True)
