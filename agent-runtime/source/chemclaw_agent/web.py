"""Local Agent panel using the existing workbench HTTP and static-file helpers."""

from http import HTTPStatus
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import re
from threading import Lock, Thread
from urllib.parse import urlsplit

from chemclaw_v032.configs import ROOT
from chemclaw_v032.protocol import Rejected
from chemclaw_v032.server import WorkbenchRequest, WorkbenchServer

from .capabilities import query_capabilities
from .model_gateway import GatewayError, gateway
from .runtime import Job, STATIC_ARTIFACTS


ASSETS = {"agent.html": "text/html; charset=utf-8", "agent.mjs": "text/javascript",
          "agent.css": "text/css", "styles.css": "text/css", "views.mjs": "text/javascript",
          "model.mjs": "text/javascript"}
MIMES = {".mp4": "video/mp4", ".json": "application/json", ".jsonl": "application/x-ndjson",
         ".csv": "text/csv; charset=utf-8", ".md": "text/markdown; charset=utf-8", ".html": "text/html; charset=utf-8", ".zip": "application/zip"}
RUN_ROUTE = r"/api/agent/runs/(AGT-[A-F0-9]{16})(?:/(.*))?"
MEMBER_FILE = r"files/simulation/runs/(?:ZIF8|SIM)-[A-F0-9]{16}/(?:report\.html|report\.json|report\.md|samples\.csv|inventory\.csv|events\.jsonl|audit\.json)"


class AgentServer(WorkbenchServer):
    def __init__(self, address, root, options):
        self.root, self.options = Path(root), options
        self.guard = Lock()
        self.active = None
        ThreadingHTTPServer.__init__(self, address, AgentRequest)

    def model_profiles(self):
        folder = ROOT / "configs" / "model-profiles"
        profiles = {"default": self.options["config"]}
        for path in sorted(folder.glob("*.json")):
            if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", path.stem) and path.stem != "default" and not path.is_symlink():
                profiles[path.stem] = path
        return profiles

    def model_config(self, profile):
        profiles = self.model_profiles()
        if not isinstance(profile, str) or profile not in profiles:
            raise Rejected("unknown_model_profile")
        return profiles[profile]

    def launch(self, body):
        if (body.keys() - {"request", "action", "model_profile"} or not {"request", "action"} <= body.keys()
                or body["action"] not in ("plan", "run") or not isinstance(body["request"], str)):
            raise Rejected("invalid_agent_launch")
        with self.guard:
            if self.active and self.active.is_alive():
                raise Rejected("run_control_busy")
            config = self.model_config(body.get("model_profile", "default"))
            job = Job.create(self.root, body["request"], **{**self.options, "config": config})
            self.active = Thread(target=job.process, kwargs={"run": body["action"] == "run"}, daemon=False)
            self.active.start()
        return job.status()


class AgentRequest(WorkbenchRequest):
    def _local(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            raise Rejected("non_local_request_host")
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site is not None and fetch_site not in {"same-origin", "none"}:
            raise Rejected("non_local_request_origin")

    def do_POST(self):
        try:
            self._local()
            route = urlsplit(self.path).path
            body = self._request_json()
            if route == "/api/agent/runs":
                self.json(self.server.launch(body), HTTPStatus.ACCEPTED)
            elif route == "/api/agent/model-test" and body.keys() <= {"model_profile"}:
                calls = []
                path = self.server.model_config(body.get("model_profile", "default"))
                gateway(path).test(lambda kind, **entry: calls.append(entry))
                self.json({"status": "connected", "calls": calls})
            else:
                raise Rejected("unknown_route")
        except Rejected as exc:
            self.error(exc)
        except GatewayError as exc:
            self.error(Rejected(exc.code))
        except (OSError, ValueError):
            self.error(Rejected("invalid_agent_request_or_model_config"))

    def do_GET(self):
        try:
            self._local()
            route = urlsplit(self.path).path
            name = route.lstrip("/")
            if route == "/" or name in ASSETS:
                name = name or "agent.html"
                self.file(ROOT / "web" / name, ASSETS[name])
            elif route == "/api/agent/capabilities":
                self.json(query_capabilities())
            elif route == "/api/agent/model":
                summaries = []
                for name, path in self.server.model_profiles().items():
                    try:
                        config = gateway(path).config
                        summaries.append({"profile": name, "provider": config.provider, "model": config.model,
                                          "credential_present": bool(os.getenv(config.api_key_env))})
                    except (GatewayError, ValueError, OSError):
                        summaries.append({"profile": name, "status": "unconfigured"})
                self.json({"profiles": summaries})
            elif route == "/api/agent/runs":
                self.json({"runs": [Job.open(self.server.root, folder.name).status()
                                   for folder in sorted(self.server.root.glob("AGT-*"), reverse=True)
                                   if re.fullmatch(r"AGT-[A-F0-9]{16}", folder.name) and (folder / "status.json").is_file()]})
            elif match := re.fullmatch(RUN_ROUTE, route):
                job = Job.open(self.server.root, match[1])
                asset = match[2]
                if asset is None:
                    self.json(job.status(detail=True))
                elif (asset in {f"files/{name}" for name in (*STATIC_ARTIFACTS, job.folder.name + ".zip")}
                      or re.fullmatch(MEMBER_FILE, asset)):
                    path = job.folder / asset.removeprefix("files/")
                    if (path.is_symlink() or not path.resolve().is_relative_to(job.folder.resolve())
                            or path.suffix == ".mp4" and job.status()["status"] != "completed"):
                        raise Rejected("artifact_unavailable")
                    self.file(path, MIMES[path.suffix])
                else:
                    raise Rejected("unknown_route")
            else:
                raise Rejected("unknown_route")
        except ConnectionError:
            self.close_connection = True
        except Rejected as exc:
            self.error(exc)
        except (OSError, ValueError):
            self.error(Rejected("invalid_agent_request"))


def serve(root, port, **options):
    with AgentServer(("127.0.0.1", port), root, options) as server:
        print(f"ChemClaw Agent Workbench at http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
