"""Local simulation workbench, read-only projections and ordered event streaming."""

from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import re
from time import monotonic, sleep
from urllib.parse import parse_qs, unquote, urlsplit

from .protocol import ROOT, Rejected, load_json
from .report import report_data
from .runtime import Runtime, compile_campaign, first_readback
from .store import FINISHED, dumps, iso_now
from .world import load_layout, layouts, passports


LOG = logging.getLogger(__name__)
WEB = ROOT / "web"
STATIC = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/styles.css": ("styles.css", "text/css"), **{f"/{name}.mjs": (f"{name}.mjs", "text/javascript")
                                                        for name in ("app", "model", "views")}}
EXPORTS = {"report.html": "text/html", "report.json": "application/json", "report.md": "text/markdown", "samples.csv": "text/csv",
           "inventory.csv": "text/csv", "events.jsonl": "application/x-ndjson", "initial_world.json": "application/json",
           "final_world.json": "application/json", "audit.json": "application/json",
           "video_index.json": "application/json", "overview.mp4": "video/mp4", "overhead.mp4": "video/mp4",
           "clamp.mp4": "video/mp4"}
CAMERAS = {"overview", "overhead", "clamp"}


class Frames:
    """Only its render thread owns the OpenGL context. The runtime owns simulation data."""
    def __init__(self):
        self.thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mujoco-render")
        self.renderer = None
        self.layout_id = None
        self.cached = {}

    def render(self, world, camera, latest):
        from .recording import FrameRenderer
        from .scene import Workcell

        layout_id = world["layout_id"]
        if self.layout_id != layout_id or self.renderer is None:
            self.close_context()
            self.renderer = FrameRenderer(Workcell(layout_id))
            self.layout_id = layout_id
        seq, wall_time, frame, sim_time = latest or (world["last_event_seq"], iso_now(),
                                                      first_readback(self.renderer.scene, world), world["sim_time_s"])
        token = (world["run_id"], seq, wall_time if latest else None, frame["t_s"])
        entry = self.cached.get(camera)
        if not entry or entry[0] != token:
            entry = (token, self.renderer.png(frame, camera))
            self.cached[camera] = entry
        return entry[1], seq, wall_time, frame["t_s"], sim_time

    def close_context(self):
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None
        self.cached.clear()

    def close(self):
        self.thread.submit(self.close_context).result()
        self.thread.shutdown(wait=True)


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, runtime):
        self.runtime = runtime
        self.frames = Frames()
        self.spatial = {}
        super().__init__(address, WorkbenchRequest)

    def server_close(self):
        super().server_close()
        self.frames.close()


class WorkbenchRequest(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def runtime(self):
        return self.server.runtime

    def log_message(self, format, *args):
        LOG.debug(format, *args)

    def _headers(self, code, content_type, length=None, **extra):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if length is not None:
            self.send_header("Content-Length", str(length))
        for name, value in extra.items():
            self.send_header(name, str(value))
        self.end_headers()

    def json(self, body, code=200):
        data = dumps(body).encode("utf-8")
        self._headers(code, "application/json; charset=utf-8", len(data))
        self.wfile.write(data)

    def error(self, error):
        missing = {"unknown_run", "artifact_unavailable", "unknown_route"}
        conflict = {"idempotency_payload_conflict", "run_control_busy", "control_not_permitted"}
        code = 404 if error.reason in missing else 409 if error.reason in conflict else 400
        self.json({"error": error.reason, "details": error.details, "message": error.reason}, code)

    def _request_json(self):
        allowed = {f"http://localhost:{self.server.server_port}", f"http://127.0.0.1:{self.server.server_port}"}
        if self.headers.get("Origin") is not None and self.headers["Origin"] not in allowed:
            raise Rejected("non_local_request_origin")
        if self.headers.get_content_type() != "application/json":
            raise Rejected("expected_json_request")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 131072:
            self.close_connection = True
            raise Rejected("invalid_request_length", bytes=size)
        result = json.loads(self.rfile.read(size))
        if not isinstance(result, dict):
            raise Rejected("expected_json_object")
        return result

    def do_POST(self):
        try:
            path = urlsplit(self.path).path
            body = self._request_json()
            if path == "/api/v2/protocols/compile":
                plan, layout, _ = compile_campaign(body)
                self.json({**plan, "layout_id": layout["layout_id"], "valid": True,
                           "physical_preflight": "scheduled_when_run_starts"})
            elif path == "/api/v2/runs":
                self.json(self.runtime.create(body, self.headers.get("Idempotency-Key")), HTTPStatus.ACCEPTED)
            elif match := re.fullmatch(r"/api/v2/runs/(ZIF8-[A-Z0-9]+)/control", path):
                if set(body) != {"action"}:
                    raise Rejected("expected_control_action")
                response = self.runtime.control(match[1], body["action"], self.headers.get("Idempotency-Key"))
                self.json({**response, "accepted_seq": response["last_event_seq"]}, HTTPStatus.ACCEPTED)
            else:
                raise Rejected("unknown_route")
        except Rejected as exc:
            self.error(exc)
        except (ValueError, UnicodeDecodeError) as exc:
            self.error(Rejected("invalid_request", reason_detail=str(exc)))
        except (OSError, TimeoutError):
            self.close_connection = True

    def do_GET(self):
        try:
            url = urlsplit(self.path)
            path = unquote(url.path)
            if path in STATIC:
                name, media = STATIC[path]
                self.file(WEB / name, media)
            elif path == "/api/v2/capabilities":
                self.json({"mode": "mujoco", "offline_only": True, "controller": "deterministic",
                           "protocols": [{"id": "zif8_screen_v1", "label": "ZIF-8 前驱体配方筛选"}],
                           "profiles": ["full", "mini"], "layouts": [{"id": item, "label": load_layout(item)["label"]}
                                                                         for item in layouts()], "cameras": sorted(CAMERAS)})
            elif path == "/api/v2/runs":
                self.json({"runs": self.runtime.store.runs()})
            elif match := re.fullmatch(r"/api/v2/runs/(ZIF8-[A-Z0-9]+)/(.*)", path):
                self.run_get(match[1], match[2], parse_qs(url.query))
            else:
                raise Rejected("unknown_route")
        except Rejected as exc:
            self.error(exc)
        except ConnectionError:
            self.close_connection = True
        except ValueError as exc:
            self.error(Rejected("invalid_request", reason_detail=str(exc)))

    def run_get(self, run_id, resource, query):
        store = self.runtime.store
        world = store.snapshot(run_id)
        after = int(query.get("after_seq", [0])[0])
        if after < 0:
            raise Rejected("invalid_event_cursor")
        directory = self.runtime.run_dir(run_id)
        videos = directory / "video-complete" if (directory / "video-complete" / "video_index.json").is_file() else directory / "video"
        if resource == "snapshot":
            self.json(world)
        elif resource == "events":
            self.json(store.events(run_id, after))
        elif resource == "stream":
            self.stream(run_id, max(after, int(self.headers.get("Last-Event-ID", 0))))
        elif resource == "samples":
            self.json({"samples": passports(world), "world_revision": world["world_revision"], "last_event_seq": world["last_event_seq"]})
        elif resource == "workspace":
            from .scene import Workcell
            layout_id = world["layout_id"]
            scene = self.server.spatial.get(layout_id)
            if scene is None:
                scene = self.server.spatial.setdefault(layout_id, Workcell(layout_id))
            self.json({**scene.describe(world), "modules": world["modules"], "vials": world["vials"], "caps": world["caps"],
                       "world_revision": world["world_revision"], "last_event_seq": world["last_event_seq"]})
        elif resource == "report":
            data = report_data(store, run_id)
            data["exports"] = [{"name": file, "url": f"/api/v2/runs/{run_id}/files/{file}"}
                               for file in EXPORTS if file not in {"overview.mp4", "overhead.mp4", "clamp.mp4", "video_index.json"}
                               and (directory / file).is_file()]
            self.json(data)
        elif resource == "video-index":
            video = videos / "video_index.json"
            data = load_json(video) if video.is_file() else {"run_id": run_id, "videos": [], "status": "not_recorded"}
            if video.is_file():
                data["assets"] = [{"name": file, "url": f"/api/v2/runs/{run_id}/files/{file}"}
                                  for file in ("overview.mp4", "overhead.mp4", "clamp.mp4") if (video.parent / file).is_file()]
            self.json(data)
        elif resource == "frame":
            camera = query.get("camera", ["overview"])[0]
            if camera not in CAMERAS:
                raise Rejected("unknown_camera", camera=camera)
            latest = self.runtime.latest_frame(run_id)
            try:
                png, seq, wall, local_time, sim_time = self.server.frames.thread.submit(self.server.frames.render, world, camera, latest).result()
            except (ValueError, RuntimeError) as exc:
                self.json({"error": "mujoco_render_unavailable", "details": str(exc)}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            self._headers(200, "image/png", len(png), **{"X-Event-Seq": seq, "X-Frame-Time": wall,
                                                        "X-Sim-Time": sim_time, "X-Skill-Time": local_time})
            self.wfile.write(png)
        elif resource.startswith("files/") and resource[6:] in EXPORTS:
            name = resource[6:]
            folder = videos if name in {"overview.mp4", "overhead.mp4", "clamp.mp4", "video_index.json"} else directory
            self.file(folder / name, EXPORTS[name])
        else:
            raise Rejected("unknown_route")

    def file(self, path, media):
        if not path.is_file():
            raise Rejected("artifact_unavailable", name=path.name)
        size = path.stat().st_size
        start, end, code = 0, size - 1, 200
        if media == "video/mp4" and self.headers.get("Range"):
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers["Range"])
            if match:
                start = int(match[1])
                end = min(end, int(match[2])) if match[2] else end
                code = 206
            if not match or start > end:
                self._headers(416, media, 0, **{"Content-Range": f"bytes */{size}"})
                return
        extra = {"Accept-Ranges": "bytes"} if media == "video/mp4" else {}
        if code == 206:
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        remaining = end - start + 1
        self._headers(code, media + ("; charset=utf-8" if media.startswith("text/") else ""), remaining, **extra)
        with Path(path).open("rb") as stream:
            stream.seek(start)
            while remaining:
                block = stream.read(min(1 << 16, remaining))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)

    def stream(self, run_id, after):
        self._headers(200, "text/event-stream; charset=utf-8", Connection="close", **{"X-Accel-Buffering": "no"})
        self.close_connection = True
        window_end = monotonic() + 25
        heartbeat = monotonic() + 4
        self.wfile.write(b"retry: 400\n\n")
        while monotonic() < window_end:
            reading = self.runtime.store.events(run_id, after, limit=64)
            for event in reading["events"]:
                after = event["seq"]
                self.wfile.write(f"id: {after}\ndata: {dumps(event)}\n\n".encode("utf-8"))
            if reading["events"]:
                self.wfile.flush()
            if after >= reading["last_event_seq"]:
                if self.runtime.store.snapshot(run_id)["status"] in FINISHED:
                    break
                if monotonic() > heartbeat:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    heartbeat = monotonic() + 4
                sleep(.1)


def serve(state_dir, port):
    runtime = Runtime(state_dir)
    with WorkbenchServer(("127.0.0.1", port), runtime) as server:
        runtime.restore()
        print(f"ChemClaw Harness v0.3 http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
