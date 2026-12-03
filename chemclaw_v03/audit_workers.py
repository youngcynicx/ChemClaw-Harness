"""Evaluate complete, immutable skill candidates on isolated MuJoCo data."""

from concurrent.futures import ProcessPoolExecutor, TimeoutError
from dataclasses import replace
from hashlib import sha256
import json
import multiprocessing
from pathlib import Path


_inspector = None


def _initialise(layout_id, expected_scene_hash, expected_evaluator):
    from . import audit
    from .recording import scene_digest
    from .scene import Workcell

    global _inspector
    scene = Workcell(layout_id)
    if scene_digest(scene) != expected_scene_hash or sha256(Path(audit.__file__).read_bytes()).hexdigest() != expected_evaluator:
        raise ValueError("Audit worker scene differs from the runtime model")
    _inspector = audit.TrajectoryAuditor(scene)


def _evaluate(frames):
    from .motion import trace_fingerprint

    return dict(_inspector.evaluate(frames), dense_preflight_sha256=trace_fingerprint(frames))


class CandidateAudits:
    def __init__(self, backend, workers, scene_hash, cache_directory):
        from . import audit
        import mujoco
        import numpy as np

        self.backend = backend
        self.cache = Path(cache_directory)
        self.cache.mkdir(parents=True, exist_ok=True)
        evaluator = sha256(Path(audit.__file__).read_bytes()).hexdigest()
        self.cache_namespace = f"{scene_hash}/{evaluator}/{mujoco.__version__}/{np.__version__}"
        self.pool = (ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                                         initializer=_initialise, initargs=(backend.scene.layout_id, scene_hash, evaluator))
                     if workers > 1 else None)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)

    def _cached(self, fingerprint):
        key = sha256(f"{self.cache_namespace}/{fingerprint}".encode("ascii")).hexdigest()
        path = self.cache / f"{key}.json"
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return path, None
        if (not isinstance(record, dict) or record.get("namespace") != self.cache_namespace or record.get("status") != "passed"
                or record.get("dense_preflight_sha256") != fingerprint):
            return path, None
        return path, record

    def inspect(self, items, motion_rejected, *, check_control=None):
        from .motion import trace_fingerprint
        from .runtime import write_json

        receipts = {index: self._cached(trace_fingerprint(item.motion.frames)) for index, item in enumerate(items)
                    if item.motion is not None}
        futures = ({index: self.pool.submit(_evaluate, items[index].motion.frames)
                    for index, (_, record) in receipts.items() if record is None} if self.pool is not None else {})
        try:
            for index, item in enumerate(items):
                if item.motion is None:
                    continue
                if check_control:
                    check_control()
                path, cached = receipts[index]
                if cached is not None:
                    yield index, replace(item.motion, audit=dict(cached, independent_cache_hit=True))
                    continue
                future = futures.get(index)
                if future is None:
                    audit = self.backend.validate(item.motion).audit
                else:
                    while True:
                        try:
                            audit = future.result(timeout=0.5)
                            break
                        except TimeoutError:
                            if check_control:
                                check_control()
                if audit["status"] != "passed":
                    raise motion_rejected("independent trajectory preflight rejected the skill",
                                          {"audit": audit, "step_id": item.step["id"], "kind": "independent_audit"})
                write_json(path, dict(audit, namespace=self.cache_namespace))
                yield index, replace(item.motion, audit=audit)
        finally:
            for future in futures.values():
                future.cancel()
