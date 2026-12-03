"""Render actual checkpoints or encode the applied trajectories of one run."""

from contextlib import ExitStack
from copy import copy
from dataclasses import dataclass
from hashlib import file_digest, sha256
import gzip
import json
from math import ceil, pi
import os
from pathlib import Path
import shutil
import struct
import subprocess
from threading import get_ident
import zlib

import mujoco
import numpy as np

from .audit import State, pose_match, pose_value, quat_matrix


STATUS_TITLES = {
    'campaign.completed': 'Campaign completed',
    'campaign.failed': 'Campaign failed validation',
    'campaign.retry_from_checkpoint': 'Resuming from recorded checkpoint',
    'campaign.stopped': 'Campaign stopped',
}


def png_bytes(rgb):
    """Encode the RGB readback without adding a graphics library to the runtime."""
    height, width, channels = rgb.shape
    if channels != 3 or rgb.dtype != np.uint8:
        raise ValueError('Expected an 8-bit RGB framebuffer')

    def chunk(tag, payload):
        body = tag + payload
        return struct.pack('>I', len(payload)) + body + struct.pack('>I', zlib.crc32(body))

    rows = np.zeros((height, width * 3 + 1), dtype=np.uint8)
    rows[:, 1:] = rgb.reshape(height, width * 3)
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(rows.tobytes(), level=2)) + chunk(b'IEND', b''))


class FrameRenderer:
    """A thread-owned render context and an isolated copy of the geometry."""

    def __init__(self, scene, width=640, height=400):
        self.scene = scene
        self.model = copy(scene.model)
        self.model.vis.global_.offwidth = max(width, self.model.vis.global_.offwidth)
        self.model.vis.global_.offheight = max(height, self.model.vis.global_.offheight)
        self.data = mujoco.MjData(self.model)
        self.renderer = mujoco.Renderer(self.model, width=width, height=height)
        self.owner = get_ident()
        self.colours = self.model.geom_rgba.copy()
        self.liquid_geoms = getattr(scene, 'liquid_geoms', {})
        self.module_labels = tuple(getattr(scene, 'modules', {}))
        self.dock_labels = {}
        for dock in getattr(scene, 'docks', {}):
            origin, quat = pose_value(scene.dock_pose(dock))
            self.dock_labels[dock] = origin, origin + quat_matrix(quat) @ np.array((-.074, -.047, .002))
        self.active_vial = None
        self.liquid_geometry = {}
        for vial in self.liquid_geoms:
            spec = scene.bottle_spec(vial)
            fields = ('body_diameter_mm', 'wall_mm', 'bottom_mm', 'glass_height_mm')
            diameter, wall, bottom, glass_height = (spec[field] if isinstance(spec, dict)
                                                   else getattr(spec, field) for field in fields)
            self.liquid_geometry[vial] = ((diameter / 2. - wall) * .001, bottom * .001, glass_height * .001)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        self.require_owner()
        self.renderer.close()

    def require_owner(self):
        if get_ident() != self.owner:
            raise RuntimeError('MuJoCo renderer must be called by its creating thread')

    def load(self, frame):
        self.require_owner()
        state = State.read(self.model, frame)
        self.data.time = state.t
        self.data.qpos[:] = state.qpos
        self.data.mocap_pos[:] = state.pos
        self.data.mocap_quat[:] = state.quat
        grasp = state.contacts.get('grasp') or {}
        thread = state.contacts.get('thread') or {}
        mark = state.mark or {}
        active = state.contacts.get('tip_vial') or thread.get('vial_id') or mark.get('vial_id') or grasp.get('entity_id')
        if active and active.startswith('CAP-'):
            active = f"V-{active.removeprefix('CAP-')}"
        self.active_vial = active if active in self.liquid_geoms else None
        volumes = frame.get('liquid_volume_uL', {})
        for vial, geom in self.liquid_geoms.items():
            radius, floor, mouth = self.liquid_geometry[vial]
            vol = volumes.get(vial, 0)
            if not isinstance(vol, (int, float)) or not np.isfinite(vol) or vol < 0:
                raise ValueError(f'Invalid liquid volume for {vial}')
            thickness = min(mouth - floor, vol * 1e-9 / (pi * radius ** 2))
            self.model.geom_size[geom, 1] = max(.0001, thickness / 2.)
            self.model.geom_pos[geom, 2] = floor + thickness / 2.
            self.model.geom_rgba[geom, 3] = (self.colours[geom, 3] or .68) if vol else 0.
        mujoco.mj_kinematics(self.model, self.data)
        mujoco.mj_camlight(self.model, self.data)

    def rgb(self, camera):
        self.require_owner()
        self.renderer.update_scene(self.data, camera=camera)
        shown = set()
        if camera == 'overhead':
            modules = {key: self.data.body(key).xpos for key in self.module_labels}
            for dock, (seat, position) in self.dock_labels.items():
                occupant = next((key for key, xyz in modules.items() if np.linalg.norm(xyz - seat) < .0001), None)
                label = f'{dock} / {occupant}' if occupant else dock
                self.label(label, position)
                if occupant:
                    shown.add(occupant)
        if camera in ('overview', 'overhead'):
            for module in self.module_labels:
                if module in shown:
                    continue
                body = self.data.body(module)
                offset = body.xmat.reshape(3, 3) @ np.array((-.040, -.038, .032))
                self.label(module, body.xpos + offset)
        if self.active_vial is not None:
            height = self.liquid_geometry[self.active_vial][2]
            self.label(self.active_vial.removeprefix('V-'), self.data.body(self.active_vial).xpos + (0., 0., height + .024))
        return self.renderer.render()

    def label(self, label, position):
        view = self.renderer.scene
        if view.ngeom >= view.maxgeom:
            return
        item = view.geoms[view.ngeom]
        mujoco.mjv_initGeom(item, mujoco.mjtGeom.mjGEOM_LABEL, np.zeros(3), np.asarray(position),
                            np.eye(3).reshape(-1), np.array((.12, .16, .18, 1.), dtype=np.float32))
        item.label = label
        view.ngeom += 1

    def png(self, frame, camera='overview'):
        self.load(frame)
        return png_bytes(self.rgb(camera))


def ffmpeg_executable(explicit=None):
    configured = explicit or os.environ.get('CHEMCLAW_FFMPEG')
    if configured:
        path = Path(configured)
        found = str(path.resolve()) if path.is_file() else shutil.which(str(configured))
        if found is None:
            raise FileNotFoundError(f'FFmpeg executable is unavailable at {configured}')
        return found
    found = shutil.which('ffmpeg')
    if found:
        return found
    try:
        import imageio_ffmpeg
    except ImportError as error:
        raise FileNotFoundError('FFmpeg is required via --ffmpeg, CHEMCLAW_FFMPEG, PATH, or imageio-ffmpeg') from error
    return imageio_ffmpeg.get_ffmpeg_exe()


def read_trajectory(path):
    path = Path(path)
    source = gzip.open if path.suffix == '.gz' else open
    with source(path, 'rt', encoding='utf-8') as stream:
        return json.load(stream)


def scene_digest(scene):
    """Bind applied evidence to the model and audit-relevant configuration."""
    result = sha256(scene.xml.encode('utf-8'))
    for name, data in sorted(scene.mesh_assets.items()):
        result.update(name.encode('utf-8') + b'\0')
        result.update(sha256(data).digest())
    for config in (scene.layout, scene.registry, scene.standard):
        result.update(json.dumps(config, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8'))
    result.update(mujoco.__version__.encode('ascii'))
    return result.hexdigest()


def event_trajectory(event):
    value = event.get('trajectory')
    if value is None:
        value = event.get('details', {}).get('trajectory')
    if isinstance(value, dict):
        return value.get('path')
    return value


def trajectory_for(event, source):
    if isinstance(source, dict):
        return source.get(event['seq'])
    relative = event_trajectory(event)
    if not relative:
        return None
    root = Path(source).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f'Trajectory reference leaves the run evidence directory at event {event["seq"]}')
    return path


@dataclass(frozen=True)
class Tape:
    path: Path
    digest: str
    count: int
    selected: tuple


@dataclass(frozen=True)
class Segment:
    event: dict
    tape: Tape | None
    start: int
    end: int


def inspect_tape(path, run_id, event, layout_id, last, geometry_digest, fps, speed):
    if not path:
        return None, last
    path = Path(path)
    with path.open('rb') as stream:
        digest = file_digest(stream, 'sha256').hexdigest()
    trace = read_trajectory(path)
    if (trace.get('schema') != 'chemclaw.campaign.trajectory.v2' or trace.get('layout_id') != layout_id
            or trace.get('run_id') != run_id or trace.get('step_id') != event.get('step_id')
            or trace.get('transaction_id') != event.get('transaction_id') or trace.get('source') != 'applied_mujoco_readback'
            or digest != event.get('trajectory_sha256')):
        raise ValueError(f'Inconsistent run, layout, transaction, or checksum at event {event["seq"]}')
    if trace.get('scene_sha256') != geometry_digest:
        raise ValueError(f'Current MuJoCo scene differs from the applied model at event {event["seq"]}')
    frames = trace['frames']
    if not frames or last is not None and not pose_match(last, frames[0]):
        raise ValueError(f'Trajectory seam differs from the prior readback at event {event["seq"]}')
    times = np.asarray([f['t_s'] for f in frames], dtype=float)
    if not np.isfinite(times).all() or np.any(np.diff(times) < 0.) or times[0] < 0.:
        raise ValueError(f'Missing or unordered simulation clock at event {event["seq"]}')
    duration = float(times[-1] - times[0])
    if event.get('duration_s') is not None and abs(float(event['duration_s']) - duration) > 1e-7:
        raise ValueError(f'Applied duration differs from its committed event at sequence {event["seq"]}')
    count = max(2, ceil(duration * fps / speed) + 1)
    targets = np.linspace(times[0], times[-1], count)
    selected = np.searchsorted(times, targets, side='right') - 1
    selected[0], selected[-1] = 0, len(frames) - 1
    visible_marks = np.asarray([i for i, frame in enumerate(frames) if frame.get('mark')], dtype=int)
    selected = tuple(map(int, np.sort(np.r_[selected, np.setdiff1d(visible_marks, selected)])))
    return Tape(path, digest, len(frames), selected), frames[-1]


def schedule(scene, trajectories, events, *, run_id, fps, speed, initial_frame):
    """Validate the event chain while loading at most one applied skill at a time."""
    output = []
    geometry_digest = scene_digest(scene)
    cursor, last_seq, last_sim_time, last = 0, 0, 0., initial_frame
    for event in events:
        seq, t = event['seq'], float(event['sim_time_s'])
        if event['run_id'] != run_id or seq != last_seq + 1 or not np.isfinite(t) or t < last_sim_time:
            raise ValueError('Events must form a complete ordered stream for the selected run')
        path = trajectory_for(event, trajectories)
        tape, last = inspect_tape(path, run_id, event, scene.layout_id, last, geometry_digest, fps, speed)
        count = 0
        if tape:
            count = len(tape.selected)
        elif event['kind'] == 'clock.advance':
            count = max(1, round(fps * 1.5))
        elif event['kind'] in STATUS_TITLES and last is not None:
            count = max(1, round(fps * 1.5))
        elif cursor == 0 and initial_frame is not None:
            count = max(1, round(fps * .5))
        output.append(Segment(event, tape, cursor, cursor + count))
        cursor, last_seq, last_sim_time = cursor + count, seq, t
    if not output or cursor == 0:
        raise ValueError('No applied readback is available for the movie')
    return output


def step_frames(segment, last):
    count = segment.end - segment.start
    if not count:
        return
    if segment.tape is None:
        if last is None:
            raise ValueError('Time advance occurred before the first recorded pose')
        for _ in range(count):
            yield last
        return
    with segment.tape.path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != segment.tape.digest:
            raise ValueError(f'Trajectory changed after scheduling event {segment.event["seq"]}')
    frames = read_trajectory(segment.tape.path)['frames']
    for index in segment.tape.selected:
        yield frames[index]


def ass_time(frame, fps):
    ticks = round(frame * 100. / fps)
    hours, rest = divmod(ticks, 360000)
    minutes, rest = divmod(rest, 6000)
    seconds, cents = divmod(rest, 100)
    return f'{hours}:{minutes:02d}:{seconds:02d}.{cents:02d}'


def overlay_text(value):
    return str(value).replace('\\', '/').replace('{', '(').replace('}', ')').replace('\n', ' ').replace('\r', ' ')


def write_overlay(path, schedule, *, run_id, width, height, fps, speed):
    font = max(15, round(height * .028))
    margin = max(12, round(height * .032))
    header = f'''[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Run,Arial,{font},&H00FFFFFF,&H00FFFFFF,&H550D1E30,&H550D1E30,0,0,0,0,100,100,0,0,3,3,0,7,{margin},{margin},{margin},1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''
    with path.open('x', encoding='utf-8-sig') as subtitle:
        subtitle.write(header)
        for row in schedule:
            if row.end == row.start:
                continue
            e = row.event
            label = f'{run_id}  |  Event {e["seq"]}  |  {e.get("step_id") or e["kind"]}'
            if e['kind'] == 'clock.advance':
                before = e.get('old_time_s')
                onset = f' from {before:.1f} s' if before is not None else ''
                label += f'  |  simulation clock advanced{onset} to {e["sim_time_s"]:.1f} s'
            elif row.tape:
                label += f'  |  {speed:g}x  |  applied MuJoCo trajectory'
            elif e['kind'] in STATUS_TITLES:
                label = f'{run_id}  |  Event {e["seq"]}  |  {STATUS_TITLES[e["kind"]]}'
            else:
                label += '  |  MuJoCo readback'
            subtitle.write(f'Dialogue: 0,{ass_time(row.start, fps)},{ass_time(row.end, fps)},Run,,0,0,0,,{overlay_text(label)}\n')


def frame_stream(scene, schedule, cameras, out, executable, width, height, fps, start):
    temporary = {camera: out / f'{camera}.encoding.mp4' for camera in cameras}
    targets = {camera: out / f'{camera}.mp4' for camera in cameras}
    if any(p.exists() for p in (*temporary.values(), *targets.values())):
        raise FileExistsError('Use a new movie directory for every encode')
    with ExitStack() as stack:
        renderer = stack.enter_context(FrameRenderer(scene, width, height))
        pipes = {}
        for camera in cameras:
            errors = stack.enter_context((out / f'{camera}.ffmpeg.log').open('xb'))
            args = [executable, '-hide_banner', '-nostats', '-loglevel', 'warning', '-n',
                    '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{width}x{height}',
                    '-framerate', str(fps), '-i', 'pipe:0', '-an', '-filter_threads', '1', '-vf', 'ass=timeline.ass',
                    '-c:v', 'libx264', '-threads', '2', '-preset', 'fast', '-crf', '20', '-pix_fmt', 'yuv420p',
                    '-movflags', '+faststart', temporary[camera].name]
            kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
            pipe = subprocess.Popen(args, cwd=out, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors, **kwargs)
            pipes[camera] = pipe
            stack.callback(finish_pipe, pipe)
        last = start
        for row in schedule:
            for frame in step_frames(row, last):
                renderer.load(frame)
                for camera, pipe in pipes.items():
                    pipe.stdin.write(renderer.rgb(camera).tobytes())
                last = frame
        for camera, pipe in pipes.items():
            pipe.stdin.close()
            if pipe.wait(timeout=60) != 0:
                raise RuntimeError(f'FFmpeg failed for {camera}; see {camera}.ffmpeg.log')
    for camera in cameras:
        temporary[camera].replace(targets[camera])
    return targets


def finish_pipe(pipe):
    if pipe.stdin and not pipe.stdin.closed:
        try:
            pipe.stdin.close()
        except BrokenPipeError:
            pass
    if pipe.poll() is None:
        pipe.kill()
        pipe.wait()


def render_run(scene, trajectories, events, out, *, run_id, ffmpeg=None, initial_frame=None,
               cameras=('overview', 'overhead'), width=1920, height=1080, fps=24, speed=4.):
    """Render one unspliced run from its event stream and immutable applied tapes.

    ``trajectories`` is the run evidence root, or a map of committed event seq to
    tape path. Tapes are processed one at a time and never modified.
    """
    if not cameras or any(camera not in ('overview', 'overhead', 'clamp') for camera in cameras):
        raise ValueError('Select registered MuJoCo camera names')
    if len(set(cameras)) != len(cameras) or width < 160 or height < 120 or width % 2 or height % 2:
        raise ValueError('Each camera must be unique and movie dimensions must be even')
    if not np.isfinite(speed) or speed <= 0. or not 1 <= fps <= 60:
        raise ValueError('Invalid movie playback rate or frame rate')
    out = Path(out).resolve()
    rows = schedule(scene, trajectories, events, run_id=run_id, fps=fps, speed=speed, initial_frame=initial_frame)
    executable = ffmpeg_executable(ffmpeg)
    final_frame = rows[-1].end - 1
    out.mkdir(parents=True, exist_ok=True)
    index_path = out / 'video_index.json'
    if index_path.exists():
        raise FileExistsError('A movie index already exists for this directory')
    write_overlay(out / 'timeline.ass', rows, run_id=run_id, width=width, height=height, fps=fps, speed=speed)
    outputs = frame_stream(scene, rows, cameras, out, executable, width, height, fps, initial_frame)
    index = {'schema': 'chemclaw.campaign.video.v2', 'run_id': run_id, 'layout_id': scene.layout_id,
             'render_source': 'replay_of_applied_mujoco_readbacks', 'frame_count': final_frame + 1,
             'fps': fps, 'width': width, 'height': height, 'movement_playback_speed': speed,
             'last_event_seq': rows[-1].event['seq'], 'last_event_kind': rows[-1].event['kind'],
             'cameras': {name: path.name for name, path in outputs.items()}, 'events': []}
    for row in rows:
        e, tape = row.event, row.tape
        frame = max(0, min(final_frame, row.end - 1 if tape else row.start))
        event_index = {'event_seq': e['seq'], 'step_id': e.get('step_id'), 'kind': e['kind'],
                       'sim_time_s': e['sim_time_s'], 'wall_time_utc': e.get('wall_time_utc'),
                       'frame': frame, 'video_time_s': frame / fps, 'fast_forward': e['kind'] == 'clock.advance',
                       'first_applied_frame': row.start if tape else None,
                       'raw_trajectory_sha256': tape.digest if tape else None}
        if e['kind'] == 'clock.advance':
            event_index.update(old_time_s=e.get('old_time_s'), new_time_s=e.get('new_time_s', e['sim_time_s']),
                               clock_reason=e.get('reason'))
        index['events'].append(event_index)
    with index_path.open('x', encoding='utf-8') as stream:
        json.dump(index, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')
    return index
