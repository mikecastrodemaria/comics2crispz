"""comics2crispz - client of the crispz family CLI protocol (v1).

comics2crispz generates NOTHING itself: it talks to the family tools
(crispz-studio, crispz-qwen-edit, crispz-krea*) through the JSON contract
documented in docs/CLI_PROTOCOL.md. Two routes per engine, tried in order:

  1. the RUNNING instance (Gradio endpoints cli_caps/cli_gen at `url`) -
     warm model, shared queue, never two processes on the GPU;
  2. the tool's CLI (`czp.bat gen --spec ...`) - cold path, which redoes
     that instance detection itself (double safety net, single contract).

Config (config.json, see config-sample.json):
  "engines": {"klein": {"dir": "D:/Github/crispz-klein",
                        "url": "http://127.0.0.1:7861",
                        "czp": "D:/Github/crispz-klein/czp.bat",
                        "launch": true}, ...}
  "engine": "klein"         <- default engine

LAUNCHER (the crispz-dataset-studio pattern, ported 2026-11-30): when an
engine has a `dir`, Comic Studio can START its app itself instead of asking
the user to open a terminal - the port of `url` goes through
GRADIO_SERVER_PORT (the family apps call launch() without server_port), the
boot log goes to logs/<engine>.log, and cli_caps is polled until the app
answers. One family app at a time on the GPU: ensure() stops the child WE
started before launching another engine, and NEVER touches an app the user
started themself. A child survives a Comic Studio restart through its pid
file (adopted back, so Stop still works).

Everything is stdlib: urllib + subprocess. An engine failure comes back as
{ok: false, error} - no exception ever crosses the server.
"""

import os
import io
import json
import re
import time
import base64
import shutil
import threading
import subprocess
import urllib.parse
import urllib.request

PROTOCOL = 1
HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")

# A proxy set on the PC (HTTP_PROXY / HTTPS_PROXY, a VPN) must never carry
# requests to this machine itself: Gradio checks its own
# http://127.0.0.1:<port> at boot and, through a proxy, quits with "When
# localhost is not accessible, a shareable link must be created"
# (crispz-minimax incident, dataset-studio 2026-11-27). Both the children we
# start and this process get localhost in NO_PROXY, kept with whatever was
# already there.
_LOCAL = ("localhost", "127.0.0.1", "::1")


def _no_proxy(env):
    have = [h.strip() for h in (env.get("NO_PROXY") or env.get("no_proxy")
                                or "").split(",") if h.strip()]
    return ",".join(have + [h for h in _LOCAL if h not in have])


os.environ["NO_PROXY"] = os.environ["no_proxy"] = _no_proxy(os.environ)


def _port_of(url):
    try:
        p = urllib.parse.urlparse(url).port
        return int(p) if p else 7860
    except Exception:
        return 7860


def _pid_alive(pid):
    """Is a process with that pid running? stdlib only (no psutil)."""
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}",
                                  "/NH"], capture_output=True, text=True,
                                 timeout=10).stdout
            return str(int(pid)) in out
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _kill_pid(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                       capture_output=True, timeout=20)
    else:
        import signal
        os.kill(int(pid), signal.SIGTERM)


def resolve_python(engine_dir, explicit=None):
    """The interpreter that runs <engine_dir>/app.py, and a label for the
    log. Order: explicit > .venv > Pinokio env > a system launcher (the
    family's run.bat rule). Returns (argv_prefix list, label) or
    (None, reason)."""
    if explicit:
        if os.path.isfile(explicit):
            return [explicit], f"python key ({explicit})"
        return None, f"python key points to a missing file: {explicit}"
    win = os.name == "nt"
    cands = [(".venv", os.path.join(engine_dir, ".venv",
                                    "Scripts" if win else "bin",
                                    "python.exe" if win else "python")),
             ("Pinokio env", os.path.join(engine_dir, "env",
                                          "Scripts" if win else "bin",
                                          "python.exe" if win else "python"))]
    for label, p in cands:
        if os.path.isfile(p):
            return [p], f"{label} ({p})"
    if win and shutil.which("py"):
        return ["py", "-3"], "py -3 launcher (no .venv in the engine folder)"
    for name in ("python3", "python"):
        p = shutil.which(name)
        if p:
            return [p], f"{name} on PATH (no .venv in the engine folder)"
    return None, "no Python found (no .venv, no env, no py/python3 on PATH)"


def _gradio_call(url, name, data, post_timeout=10, get_timeout=3600):
    req = urllib.request.Request(
        f"{url.rstrip('/')}/gradio_api/call/{name}",
        data=json.dumps({"data": data}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=post_timeout) as r:
        j = json.loads(r.read().decode("utf-8"))
    eid = j.get("event_id") or j.get("hash")
    if not eid:
        raise ValueError("no event id (endpoint missing?)")
    with urllib.request.urlopen(
            f"{url.rstrip('/')}/gradio_api/call/{name}/{eid}",
            timeout=get_timeout) as r:
        text = r.read().decode("utf-8")
    m = re.search(r"data:\s*(\[[\s\S]*?\])\s*(?:\n|$)", text)
    if not m:
        raise ValueError("empty API response")
    out = json.loads(m.group(1))[0]
    return json.loads(out) if isinstance(out, str) else out


def probe(url, timeout=4):
    """caps of the instance at `url`, None when nothing answers."""
    try:
        caps = _gradio_call(url, "cli_caps", [], post_timeout=timeout,
                            get_timeout=max(timeout, 8))
        return caps if isinstance(caps, dict) and caps.get("ok") else None
    except Exception:
        return None


def _run_czp(czp_path, args, spec=None, timeout=3600):
    """Invoke a tool's czp; the spec goes through stdin ('-'), the reply is
    the LAST JSON line of stdout (contract: one JSON line)."""
    cmd = [czp_path] + args
    if czp_path.lower().endswith((".bat", ".cmd")):
        cmd = ["cmd", "/c", czp_path] + args
    # the child must WRITE UTF-8 too: on Windows a Python czp inherits a
    # cp1252 pipe and dies on the first accented LoRA / model name
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    p = subprocess.run(cmd, input=(json.dumps(spec) if spec else None),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env=env)
    for line in reversed((p.stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return {"ok": False, "error": f"czp exited {p.returncode} without JSON: "
                                  f"{(p.stderr or p.stdout or '')[-400:]}"}


class Engine:
    """One family engine: an instance URL, a czp path, and (launcher) its
    install folder so Comic Studio can start/stop its app itself."""

    def __init__(self, name, url=None, czp=None, tool=None, dir=None,
                 python=None, launch=True, boot_timeout=120):
        self.name = name
        self.url = (url or "").strip() or None
        self.czp = (czp or "").strip() or None
        self.tool = (tool or "").strip() or None   # expected identity (config)
        self._probe = (0.0, None)          # (timestamp, caps|None) cache
        # ---- launcher (dataset-studio pattern) ----
        self.dir = str(dir or "").strip()
        self.python = str(python or "").strip() or None
        self.launch_allowed = bool(launch)
        self.boot_timeout = float(boot_timeout or 120)
        self.proc = None
        self.log_path = os.path.join(LOG_DIR, f"{name}.log")
        self.pid_path = os.path.join(LOG_DIR, f"{name}.pid")
        self._lock = threading.Lock()
        self._spawn_error = None
        # A child started by a PREVIOUS Comic Studio process (the server was
        # restarted, the engine kept running): its pid file lets us adopt it,
        # so Stop still works instead of the engine becoming an orphan
        # holding the VRAM.
        self.adopted_pid = None
        try:
            with open(self.pid_path, encoding="utf-8") as fh:
                pid = int(fh.read().strip() or 0)
            if pid > 0 and _pid_alive(pid):
                self.adopted_pid = pid
            else:
                os.remove(self.pid_path)
        except (OSError, ValueError):
            pass

    def _tool_matches(self, caps):
        """L'app qui repond sur le port est-elle BIEN cet outil ? Plusieurs
        entrees de config peuvent pointer le meme port (7860): sans ce
        controle, choisir 'krea2' genererait chez crispz-studio sans un mot.
        Heuristique nom config -> nom d'outil ('studio' ~ 'crispz-studio'),
        surchargable par config engines.<n>.tool."""
        t = str((caps or {}).get("tool") or "").lower()
        if not t:
            return True                     # vieux outil sans identite: on croit
        if self.tool:
            return t == self.tool.lower()
        n = self.name.lower()
        return t == n or t == "crispz-" + n or t.endswith("-" + n)

    def alive(self, ttl=20):
        """Cached instance probe: caps dict when the instance answers, else
        None. The cache keeps per-panel face-detection calls from paying two
        extra HTTP round-trips each."""
        ts, caps = self._probe
        if time.time() - ts > ttl:
            caps = probe(self.url) if self.url else None
            self._probe = (time.time(), caps)
        return caps

    def faces(self, pil_image, timeout=180):
        """Face detection through the running instance (cli_faces endpoint):
        [{'box': (x1,y1,x2,y2), 'mouth': (x,y)|None, 'embedding': [...]|None}]
        or None when the instance is down or has no detector - the caller
        letters with the fallback placement then."""
        caps = self.alive()
        if not caps or not (caps.get("supports") or {}).get("faces"):
            return None
        buf = io.BytesIO()
        pil_image.convert("RGB").save(buf, "JPEG", quality=92)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        try:
            res = _gradio_call(self.url, "cli_faces", [b64],
                               get_timeout=timeout)
            if not (isinstance(res, dict) and res.get("ok")):
                return None
            return [{"box": tuple(f["box"]),
                     "mouth": (tuple(f["mouth"]) if f.get("mouth") else None),
                     "embedding": f.get("embedding")}
                    for f in res.get("faces") or []]
        except Exception:
            return None

    def caps(self):
        if self.url:
            inst = probe(self.url)
            if inst:
                inst["route"] = "remote"
                if not self._tool_matches(inst):
                    inst["tool_mismatch"] = True
                return inst
        if self.czp and os.path.isfile(self.czp):
            res = _run_czp(self.czp, ["caps"], timeout=120)
            res.setdefault("route", "cli")
            return res
        return {"ok": False, "name": self.name,
                "error": "no running instance and no czp path configured"}

    # ---- launcher (dataset-studio pattern) ---------------------------------
    def started_by_us(self):
        if self.proc is not None:
            return self.proc.poll() is None
        if self.adopted_pid and _pid_alive(self.adopted_pid):
            return True
        self.adopted_pid = None
        return False

    def pid(self):
        return self.proc.pid if self.proc is not None else self.adopted_pid

    def forget(self):
        self._probe = (0.0, None)

    def status(self):
        """One row of the Settings dialog: reachability, identity, the caps
        the UI cares about, and whether Comic Studio can launch/stop it."""
        caps = self.alive(ttl=5)
        sup = (caps or {}).get("supports") or {}
        return {"name": self.name, "url": self.url, "dir": self.dir,
                "running": caps is not None,
                "tool": (caps or {}).get("tool"),
                "version": (caps or {}).get("version"),
                "tool_mismatch": bool((caps or {}).get("tool_mismatch")) or
                (caps is not None and not self._tool_matches(caps)),
                "model_loaded": (caps or {}).get("model_loaded"),
                "faces": bool(sup.get("faces")),
                "edit": bool(sup.get("edit")),
                "inpaint": bool(sup.get("inpaint")),
                "img2img": sup.get("img2img"),
                "started_by_us": self.started_by_us(), "pid": self.pid(),
                "launch_allowed": self.launch_allowed and bool(self.dir),
                "czp": bool(self.czp and os.path.isfile(self.czp)),
                "log": self.log_path if os.path.isfile(self.log_path)
                else None}

    def launch(self, wait=True):
        """Starts <dir>/app.py when nothing answers at url. Returns
        {ok, started: bool, caps?} or {ok: false, error}."""
        with self._lock:
            caps = probe(self.url) if self.url else None
            if caps:
                self._probe = (time.time(), caps)
                return {"ok": True, "started": False, "caps": caps,
                        "message": f"{caps.get('tool')} already running at "
                                   f"{self.url}"}
            if not self.launch_allowed:
                return {"ok": False, "error":
                        f"engine '{self.name}' is not running at {self.url} "
                        f"and 'launch' is off in its config: start it by "
                        f"hand"}
            if not self.dir or not os.path.isdir(self.dir):
                return {"ok": False, "error":
                        f"engine '{self.name}': install folder not found "
                        f"({self.dir or 'empty'}); set 'dir' in config.json"}
            app = os.path.join(self.dir, "app.py")
            if not os.path.isfile(app):
                return {"ok": False, "error":
                        f"engine '{self.name}': no app.py in {self.dir}"}
            py, label = resolve_python(self.dir, self.python)
            if not py:
                return {"ok": False,
                        "error": f"engine '{self.name}': {label}"}
            booting = self.started_by_us()
            if not booting:
                self._spawn(py, label)
        if booting:
            # Our child is still booting (asked for seconds after Launch):
            # wait for it like a fresh launch instead of failing.
            if not wait:
                return {"ok": True, "started": True, "pid": self.pid()}
            return self.wait_ready()
        if self.proc is None:
            return self._spawn_error
        if not wait:
            return {"ok": True, "started": True, "pid": self.proc.pid}
        return self.wait_ready()

    def _spawn(self, py, label):
        self._spawn_error = None
        os.makedirs(LOG_DIR, exist_ok=True)
        env = dict(os.environ)
        env["GRADIO_SERVER_PORT"] = str(_port_of(self.url))
        env["GRADIO_SERVER_NAME"] = "127.0.0.1"
        env["NO_PROXY"] = env["no_proxy"] = _no_proxy(env)
        env.setdefault("PYTHONUTF8", "1")
        logf = open(self.log_path, "ab")
        logf.write(f"\n=== launched by comics2crispz "
                   f"{time.strftime('%Y-%m-%d %H:%M:%S')} :: {' '.join(py)} "
                   f"app.py (port {env['GRADIO_SERVER_PORT']}, "
                   f"NO_PROXY={env['NO_PROXY']})\n".encode())
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | \
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.proc = subprocess.Popen(py + ["app.py"], cwd=self.dir,
                                         env=env, stdout=logf,
                                         stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL,
                                         creationflags=flags)
        except OSError as e:
            logf.close()
            self.proc = None
            self._spawn_error = {"ok": False, "error":
                                 f"engine '{self.name}': cannot start: {e}"}
            return
        try:
            with open(self.pid_path, "w", encoding="utf-8") as fh:
                fh.write(str(self.proc.pid))
        except OSError:
            pass
        print(f"[engines] {self.name}: started pid {self.proc.pid} with "
              f"{label}, port {_port_of(self.url)}, log {self.log_path}",
              flush=True)

    def wait_ready(self, timeout=None):
        """Polls cli_caps until the app answers, the child dies, or the
        timeout (a cold family boot takes 10-25 s; the model itself loads at
        the first image)."""
        deadline = time.time() + float(timeout or self.boot_timeout)
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                return {"ok": False, "error":
                        f"engine '{self.name}' exited with code "
                        f"{self.proc.returncode} during boot; see "
                        f"{self.log_path}"}
            caps = probe(self.url, timeout=3)
            if caps:
                self._probe = (time.time(), caps)
                return {"ok": True, "started": True, "caps": caps,
                        "pid": self.pid(),
                        "message": "engine started; the model loads at the "
                                   "first panel, so it takes longer"}
            time.sleep(1.0)
        return {"ok": False, "error":
                f"engine '{self.name}' did not answer at {self.url} within "
                f"{int(self.boot_timeout)} s; see {self.log_path}"}

    def stop(self, timeout=20):
        """Terminates the child WE started. An app the user started is left
        alone (said plainly instead of killing someone else's session)."""
        if not self.started_by_us():
            self.proc = None
            self.forget()
            if self.url and probe(self.url, timeout=2):
                return {"ok": False, "error":
                        f"engine '{self.name}' at {self.url} was not "
                        f"started by Comic Studio: close it yourself"}
            return {"ok": True, "stopped": False, "message": "nothing to stop"}
        pid = self.pid()
        try:
            if self.proc is not None:
                p = self.proc
                p.terminate()
                try:
                    p.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)
            else:
                _kill_pid(pid)
                deadline = time.time() + timeout
                while _pid_alive(pid) and time.time() < deadline:
                    time.sleep(0.5)
        except Exception as e:
            return {"ok": False,
                    "error": f"engine '{self.name}': stop failed: {e}"}
        print(f"[engines] {self.name}: stopped pid {pid}", flush=True)
        self.proc, self.adopted_pid = None, None
        try:
            os.remove(self.pid_path)
        except OSError:
            pass
        self.forget()
        return {"ok": True, "stopped": True}

    def upscale(self, spec):
        """Upscale UNE image via l'op 'upscale' du protocole (ESRGAN +
        refine de l'outil) - la sortie print. Memes routes que gen()."""
        spec = dict(spec)
        spec.setdefault("protocol", PROTOCOL)
        spec.setdefault("op", "upscale")
        caps = self.alive() if self.url else None
        if caps and not self._tool_matches(caps):
            return {"ok": False,
                    "error": f"the app answering at {self.url} is "
                             f"'{caps.get('tool')}', not {self.name} - "
                             f"close it and start {self.name}'s app"}
        if caps:
            sup = caps.get("supports") or {}
            if float(spec.get("factor") or 2.0) <= 1.0 and sup.get("img2img") is False:
                return {"ok": False,
                        "error": f"{self.name} cannot do a variation: this "
                                 f"model family has no img2img pipeline "
                                 f"(Regenerate, or switch the book to studio "
                                 f"/ krea / qwen-edit for variations)"}
            try:
                return _gradio_call(self.url, "cli_upscale",
                                    [json.dumps(spec)])
            except Exception as e:
                return {"ok": False, "error": f"remote call failed: {e}"}
        if self.czp and os.path.isfile(self.czp):
            return _run_czp(self.czp, ["upscale", "--spec", "-"], spec=spec)
        return {"ok": False,
                "error": f"engine '{self.name}': no route (no instance at "
                         f"{self.url or '?'} and no czp)"}

    def edit(self, spec):
        """Image + instruction -> image via l'op 'edit' du protocole
        (Qwen-Image-Edit, Z-Image Omni). Memes routes/garde-fous que gen():
        un outil sans modele d'edition repond par un refus explicite."""
        spec = dict(spec)
        spec.setdefault("protocol", PROTOCOL)
        spec.setdefault("op", "edit")
        caps = self.alive() if self.url else None
        if caps and not self._tool_matches(caps):
            return {"ok": False,
                    "error": f"the app answering at {self.url} is "
                             f"'{caps.get('tool')}', not {self.name} - "
                             f"close it and start {self.name}'s app"}
        if caps:
            sup = caps.get("supports") or {}
            if "edit" not in sup:
                return {"ok": False,
                        "error": f"the running {self.name} app is older than "
                                 f"the edit feature - restart it with the "
                                 f"current code"}
            if not sup.get("edit"):
                return {"ok": False,
                        "error": f"{self.name} has no edit model "
                                 f"(supports.edit is false) - use qwen-edit, "
                                 f"or configure an omni model on this engine"}
            try:
                return _gradio_call(self.url, "cli_edit", [json.dumps(spec)])
            except Exception as e:
                return {"ok": False, "error": f"remote call failed: {e}"}
        if self.czp and os.path.isfile(self.czp):
            return _run_czp(self.czp, ["edit", "--spec", "-"], spec=spec)
        return {"ok": False,
                "error": f"engine '{self.name}': no route (no instance at "
                         f"{self.url or '?'} and no czp)"}

    def inpaint(self, spec):
        """Image + masque (blanc = a redessiner) + prompt LOCAL -> image via
        l'op 'inpaint' du protocole (pipeline inpaint de l'outil: tous les
        moteurs de la famille en ont un). Memes routes/garde-fous que gen()."""
        spec = dict(spec)
        spec.setdefault("protocol", PROTOCOL)
        spec.setdefault("op", "inpaint")
        caps = self.alive() if self.url else None
        if caps and not self._tool_matches(caps):
            return {"ok": False,
                    "error": f"the app answering at {self.url} is "
                             f"'{caps.get('tool')}', not {self.name} - "
                             f"close it and start {self.name}'s app"}
        if caps:
            sup = caps.get("supports") or {}
            if "inpaint" not in sup:
                return {"ok": False,
                        "error": f"the running {self.name} app is older than "
                                 f"the inpaint feature - restart it with the "
                                 f"current code"}
            if not sup.get("inpaint"):
                return {"ok": False,
                        "error": f"{self.name} cannot inpaint: this model "
                                 f"family has no inpaint pipeline (switch the "
                                 f"book to studio / krea / qwen-edit to inpaint, "
                                 f"or Regenerate the panel)"}
            try:
                return _gradio_call(self.url, "cli_inpaint",
                                    [json.dumps(spec)])
            except Exception as e:
                return {"ok": False, "error": f"remote call failed: {e}"}
        if self.czp and os.path.isfile(self.czp):
            return _run_czp(self.czp, ["inpaint", "--spec", "-"], spec=spec)
        return {"ok": False,
                "error": f"engine '{self.name}': no route (no instance at "
                         f"{self.url or '?'} and no czp)"}

    def gen(self, spec):
        """Generate ONE image. spec = a protocol dict (protocol/prompt/...).
        Prefers the instance (warm model); falls back to czp (which retries
        the instance itself before loading a pipeline)."""
        spec = dict(spec)
        spec.setdefault("protocol", PROTOCOL)
        spec.setdefault("op", "gen")
        caps = self.alive() if self.url else None
        if caps and not self._tool_matches(caps):
            # NE PAS generer chez le mauvais outil, et ne pas non plus
            # charger un pipeline froid pendant qu'une autre app tient le
            # GPU: refus explicite, l'utilisateur choisit.
            return {"ok": False,
                    "error": f"the app answering at {self.url} is "
                             f"'{caps.get('tool')}', not {self.name}. One "
                             f"engine at a time on this GPU: close the "
                             f"running app, start {self.name}'s own "
                             f"run.bat, then retry - or switch this book "
                             f"to the running engine (⚙)"}
        if caps:
            try:
                return _gradio_call(self.url, "cli_gen", [json.dumps(spec)])
            except Exception as e:
                return {"ok": False, "error": f"remote call failed: {e}"}
        if self.czp and os.path.isfile(self.czp):
            return _run_czp(self.czp, ["gen", "--spec", "-"], spec=spec)
        return {"ok": False,
                "error": f"engine '{self.name}': no route (no instance at "
                         f"{self.url or '?'} and no czp)"}


def load_engines(config, previous=None):
    """{name: Engine} from the config. Never raises: a misconfigured engine
    still exists and will fail cleanly when called. `previous` (the dict
    being replaced on a settings save) hands over the children we started,
    so a config change never orphans a running app."""
    out = {}
    for name, e in (config.get("engines") or {}).items():
        if isinstance(e, dict):
            eng = Engine(name, url=e.get("url"), czp=e.get("czp"),
                         tool=e.get("tool"), dir=e.get("dir"),
                         python=e.get("python"),
                         launch=e.get("launch", True),
                         boot_timeout=e.get("boot_timeout", 120))
            # hasattr: tests hand fake engines without the launcher part
            old = (previous or {}).get(name)
            if old is not None and hasattr(old, "started_by_us") \
                    and old.started_by_us():
                eng.proc, eng.adopted_pid = old.proc, old.adopted_pid
            out[name] = eng
    return out


def alive_child(engines):
    """The engine WE started that is still running, if any (one at a time:
    two family apps do not fit on one GPU)."""
    for e in (engines or {}).values():
        if e.started_by_us():
            return e
    return None


def ensure(engines, name, swap=False):
    """The named engine, running: probes, launches when allowed, refuses a
    second child while one WE started is alive - unless swap=True, which
    stops OUR child first (a generation run switches book engines with
    nobody there to press Stop). An app the user started is never stopped.
    Returns (engine|None, result_dict)."""
    e = (engines or {}).get(name)
    if e is None:
        return None, {"ok": False, "error":
                      f"unknown engine '{name}' (config.json 'engines')"}
    if e.alive(ttl=0):
        return e, {"ok": True, "started": False}
    other = alive_child(engines)
    if other is not None and other is not e:
        if not swap:
            return e, {"ok": False, "error":
                       f"engine '{other.name}' (started by Comic Studio) is "
                       f"still running: two family apps do not fit on one "
                       f"GPU. Stop it first (⚙ Settings)"}
        print(f"[engines] '{other.name}' stopped to free the GPU for "
              f"'{e.name}'", flush=True)
        other.stop()
    else:
        # A family app the USER started (any configured engine answering at
        # its url) also holds the GPU - never launch a second app on top of
        # it, and never stop someone else's session: refuse plainly.
        # (Incident 2026-11-30: minimax was running by hand, launching
        # another engine piled a second model onto the GPU.)
        for e2 in (engines or {}).values():
            if e2 is e or not e2.url:
                continue
            if e2.started_by_us():
                continue                     # ours: handled above
            if e2.alive(ttl=5):
                return e, {"ok": False, "error":
                           f"engine '{e2.name}' is running at {e2.url} and "
                           f"holds the GPU - two family apps do not fit on "
                           f"one GPU, and Comic Studio never stops an app "
                           f"it did not start. Close it yourself, or switch "
                           f"this book to '{e2.name}' (⚙)"}
    r = e.launch(wait=True)
    if swap and other is not None and other is not e and r.get("ok"):
        r = dict(r, swapped=other.name)
    return e, r


def stop_all(engines):
    """Stops every child we started (server shutdown)."""
    for e in (engines or {}).values():
        if e.started_by_us():
            e.stop()
