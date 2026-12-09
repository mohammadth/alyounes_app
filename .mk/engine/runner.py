#!/usr/bin/env python3
# ========================================================
# MK Agent Cloud Runner (GitHub Actions + Live Bus + Multi-CLI)
# Developer: Taha "MAKSIM"
# Phone/WhatsApp: +963 954 294 370
# Copyright (c) 2026 MAKSIM. All rights reserved.
# Warning: Unauthorised copying or distribution is prohibited.
# ========================================================

import base64
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

KILO_BASE = "https://ai-gateway.kilo.ai/api/v1"
POLL_BASE = "https://text.pollinations.ai/openai"
PROXY_HOST = "127.0.0.1"
PROXY_PORT = 8787
PROXY_BASE = f"http://{PROXY_HOST}:{PROXY_PORT}/v1"

REPO = os.environ.get("GITHUB_REPOSITORY", "").strip()
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
KILO_KEY = os.environ.get("KILO_API_KEY", "").strip()
SESS = os.environ.get("MK_SESS", "s0").strip() or "s0"
ENGINE = os.environ.get("MK_ENGINE", "opencode").strip() or "opencode"
MODEL = os.environ.get("MK_MODEL", "nvidia/nemotron-3.5-super-vl:free").strip() or "nvidia/nemotron-3.5-super-vl:free"
TASK = os.environ.get("MK_TASK", "").strip()
MODE = os.environ.get("MK_MODE", "build").strip() or "build"
HIST_IN = os.environ.get("MK_HIST", "").strip()
CHAT_ID = os.environ.get("MK_CHAT", "").strip()
AGENT_TIMEOUT = int(os.environ.get("MK_AGENT_TIMEOUT", "2400") or "2400")

NPM_PREFIX = os.path.expanduser("~/.mk-cloud/npm")
LOCAL_BIN = os.path.expanduser("~/.local/bin")
os.environ["PATH"] = f"{NPM_PREFIX}/bin:{LOCAL_BIN}:" + os.environ.get("PATH", "")

BUS_BRANCH = "bus"
SESS_PATH = f".mk/s/{SESS}/session.json"
REPLY_PATH = f".mk/s/{SESS}/reply.json"


def model_id(m):
    if not m:
        return "nvidia/nemotron-3.5-super-vl:free"
    for p in ("kilo/", "opencode/", "pollinations/", "poll/"):
        if m.startswith(p):
            return m[len(p):]
    return m


# ---------------------------------------------------------------------------
# Local Gateway Proxy (Kilo keyless/keyed + Pollinations automatic fallback)
# ---------------------------------------------------------------------------
def norm_subpath(raw_path):
    p = raw_path.split("?", 1)[0]
    q = ("?" + raw_path.split("?", 1)[1]) if "?" in raw_path else ""
    for tail in ("/chat/completions", "/responses", "/messages", "/models"):
        if p.endswith(tail):
            return tail + q
    if p.startswith("/v1/"):
        return p[3:] + q
    return p + q


class GatewayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        self._forward("GET")

    def do_POST(self):
        self._forward("POST")

    def _call_upstream(self, method, base_url, sub, body, auth_key="", fallback_model=""):
        if fallback_model and body:
            try:
                j = json.loads(body.decode("utf-8"))
                j["model"] = fallback_model
                body = json.dumps(j).encode("utf-8")
            except Exception:
                pass
        url = base_url.rstrip("/") + sub
        headers = {
            "User-Agent": "MKAgentCloud/1.8",
            "Accept": self.headers.get("Accept") or "application/json",
        }
        ct = self.headers.get("Content-Type")
        if ct:
            headers["Content-Type"] = ct
        if auth_key:
            headers["Authorization"] = f"Bearer {auth_key}"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        return urllib.request.urlopen(req, timeout=180)

    def _forward(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None
        sub = norm_subpath(self.path)
        use_poll = MODEL.startswith("pollinations/") or MODEL.startswith("poll/") or model_id(MODEL) in ("openai", "openai-fast", "mistral")
        primary_base = POLL_BASE if use_poll else KILO_BASE
        primary_key = "" if use_poll else KILO_KEY

        resp = None
        err_code = 502
        err_body = b""
        try:
            resp = self._call_upstream(method, primary_base, sub, body, auth_key=primary_key)
        except urllib.error.HTTPError as e:
            err_code = e.code
            try:
                err_body = e.read()
            except Exception:
                err_body = str(e).encode("utf-8")
            if not use_poll and e.code in (401, 402, 403, 429, 500, 502, 503, 504) and method == "POST":
                try:
                    resp = self._call_upstream(method, POLL_BASE, sub, body, auth_key="", fallback_model="openai-fast")
                except urllib.error.HTTPError as e2:
                    err_code = e2.code
                    err_body = e2.read() if hasattr(e2, "read") else str(e2).encode("utf-8")
                except Exception as e2:
                    err_body = str(e2).encode("utf-8")
        except Exception as e:
            err_body = str(e).encode("utf-8")
            if not use_poll and method == "POST":
                try:
                    resp = self._call_upstream(method, POLL_BASE, sub, body, auth_key="", fallback_model="openai-fast")
                except Exception:
                    pass

        if resp is None:
            out = err_body or json.dumps({"error": {"message": "Upstream gateway unavailable"}}).encode("utf-8")
            self.send_response(err_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return

        try:
            status = getattr(resp, "status", 200)
            ctype = resp.headers.get("Content-Type") or "application/json"
            is_stream = "event-stream" in ctype.lower()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            if is_stream:
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = resp.read(1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            else:
                data = resp.read()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        finally:
            try:
                resp.close()
            except Exception:
                pass


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


_PROXY_SRV = None


def start_proxy():
    global _PROXY_SRV
    if _PROXY_SRV is not None:
        return True
    srv = ThreadedServer((PROXY_HOST, PROXY_PORT), GatewayHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _PROXY_SRV = srv
    print(f"[mk-cloud] local gateway proxy ready on {PROXY_BASE}", flush=True)
    return True


# ---------------------------------------------------------------------------
# GitHub Contents Bus (branch `bus`)
# ---------------------------------------------------------------------------
class Bus:
    def __init__(self):
        self.shas = {}
        self.writes = 0
        self.last_write = 0.0
        self.events = []
        self.last_ev = 0.0
        self.stream_text = ""
        self.phase = "starting"
        self.ready = False

    def _gh(self, method, path, payload=None):
        if not REPO or not TOKEN:
            return None
        url = f"https://api.github.com/repos/{REPO}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "MKAgentCloud/1.8",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        return json.loads(urllib.request.urlopen(req, timeout=25).read().decode("utf-8"))

    def ensure_branch(self):
        if not REPO or not TOKEN or self.ready:
            return
        try:
            self._gh("GET", f"/git/ref/heads/{BUS_BRANCH}")
            self.ready = True
            return
        except Exception:
            pass
        try:
            repo_info = self._gh("GET", "")
            default_br = (repo_info or {}).get("default_branch") or "main"
            ref = self._gh("GET", f"/git/ref/heads/{default_br}")
            sha = ref["object"]["sha"]
            self._gh("POST", "/git/refs", {"ref": f"refs/heads/{BUS_BRANCH}", "sha": sha})
            self.ready = True
        except Exception as e:
            print(f"[mk-cloud] bus branch init note: {e}", flush=True)

    def put_json(self, rel_path, obj, force=False):
        if not REPO or not TOKEN:
            return
        now = time.time()
        if not force and (self.writes >= 200 or (now - self.last_write) < 1.5):
            return
        self.ensure_branch()
        raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        b64 = base64.b64encode(raw).decode("ascii")
        sha = self.shas.get(rel_path)
        if not sha:
            try:
                cur = self._gh("GET", f"/contents/{rel_path}?ref={BUS_BRANCH}")
                sha = (cur or {}).get("sha")
            except Exception:
                sha = None
        body = {"message": f"mk-bus: {SESS}", "content": b64, "branch": BUS_BRANCH}
        if sha:
            body["sha"] = sha
        for attempt in range(2):
            try:
                res = self._gh("PUT", f"/contents/{rel_path}", body)
                new_sha = ((res or {}).get("content") or {}).get("sha")
                if new_sha:
                    self.shas[rel_path] = new_sha
                self.writes += 1
                self.last_write = time.time()
                return
            except urllib.error.HTTPError as e:
                if e.code in (409, 422) and attempt == 0:
                    try:
                        cur = self._gh("GET", f"/contents/{rel_path}?ref={BUS_BRANCH}")
                        body["sha"] = (cur or {}).get("sha")
                    except Exception:
                        body.pop("sha", None)
                    continue
                return
            except Exception:
                return

    def emit(self, kind, text, force=False):
        now = time.time()
        if not force and kind != "done" and (now - self.last_ev) < 1.1:
            return
        self.last_ev = now
        self.events.append({
            "id": len(self.events) + 1,
            "kind": kind,
            "text": (text or "")[:1200],
            "at": int(now * 1000),
        })
        if len(self.events) > 80:
            self.events = self.events[-80:]
        self.flush(force=force)

    def flush(self, force=False):
        self.put_json(SESS_PATH, {
            "sess": SESS,
            "phase": self.phase,
            "engine": ENGINE,
            "model": MODEL,
            "events": self.events,
            "stream": self.stream_text[-4000:],
            "updated": int(time.time() * 1000),
        }, force=force)

    def read_history(self):
        if not CHAT_ID or not REPO or not TOKEN:
            return HIST_IN
        try:
            self.ensure_branch()
            cur = self._gh("GET", f"/contents/hist/{CHAT_ID}.jsonl?ref={BUS_BRANCH}")
            raw = base64.b64decode((cur or {}).get("content") or "").decode("utf-8", errors="replace")
            lines = [json.loads(x) for x in raw.splitlines() if x.strip()][-8:]
            out = []
            for it in lines:
                out.append(f"User: {it.get('u', '')}\nAssistant: {it.get('a', '')}")
            return "\n\n".join(out)
        except Exception:
            return HIST_IN

    def append_history(self, user_text, reply_text):
        if not CHAT_ID or not REPO or not TOKEN:
            return
        try:
            self.ensure_branch()
            p = f"hist/{CHAT_ID}.jsonl"
            prev = ""
            sha = None
            try:
                cur = self._gh("GET", f"/contents/{p}?ref={BUS_BRANCH}")
                sha = (cur or {}).get("sha")
                prev = base64.b64decode((cur or {}).get("content") or "").decode("utf-8", errors="replace")
            except Exception:
                pass
            row = json.dumps({"u": user_text[:2000], "a": reply_text[:4000], "at": int(time.time())}, ensure_ascii=False)
            nxt = (prev.rstrip("\n") + "\n" + row + "\n").lstrip("\n")
            body = {
                "message": f"mk-hist: {CHAT_ID}",
                "content": base64.b64encode(nxt.encode("utf-8")).decode("ascii"),
                "branch": BUS_BRANCH,
            }
            if sha:
                body["sha"] = sha
            self._gh("PUT", f"/contents/{p}", body)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Engine Setup & Configs
# ---------------------------------------------------------------------------
NPM_ENGINES = {
    "opencode": "opencode-ai@1.19.6",
    "qwen": "@qwen-code/qwen-code",
    "crush": "@charmland/crush",
    "pi": "@mariozechner/pi-coding-agent",
    "continue": "@continuedev/cli",
}

PIP_ENGINES = {
    "aider": "aider-chat",
    "mini": "mini-swe-agent",
    "openhands": "openhands-ai",
}


def setup_engine():
    os.makedirs(NPM_PREFIX, exist_ok=True)
    os.makedirs(LOCAL_BIN, exist_ok=True)
    print(f"[mk-cloud] setting up engine={ENGINE}", flush=True)
    if ENGINE in NPM_ENGINES:
        pkg = NPM_ENGINES[ENGINE]
        bin_name = "cn" if ENGINE == "continue" else ENGINE
        if shutil.which(bin_name):
            print(f"[mk-cloud] {bin_name} already cached", flush=True)
            return 0
        rc = subprocess.call(["npm", "install", "-g", "--prefix", NPM_PREFIX, pkg])
        return rc
    if ENGINE in PIP_ENGINES:
        pkg = PIP_ENGINES[ENGINE]
        bin_name = "mini" if ENGINE == "mini" else ENGINE
        if shutil.which(bin_name):
            return 0
        return subprocess.call([sys.executable, "-m", "pip", "install", "--user", "--quiet", pkg])
    if ENGINE == "goose":
        if shutil.which("goose"):
            return 0
        return subprocess.call(["bash", "-c", "curl -fsSL https://github.com/block/goose/releases/download/stable/download_cli.sh | CONFIGURE=false bash"])
    # fallback to opencode
    if not shutil.which("opencode"):
        return subprocess.call(["npm", "install", "-g", "--prefix", NPM_PREFIX, "opencode-ai@1.19.6"])
    return 0


def write_engine_config():
    mid = model_id(MODEL)
    if ENGINE == "opencode" or not shutil.which(ENGINE):
        cfg_dir = os.path.expanduser("~/.config/opencode")
        os.makedirs(cfg_dir, exist_ok=True)
        cfg = {
            "$schema": "https://opencode.ai/config.json",
            "autoupdate": False,
            "share": "disabled",
            "provider": {
                "kilo": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "MK Cloud Gateway",
                    "options": {"baseURL": PROXY_BASE, "apiKey": "mk-local"},
                    "models": {mid: {"name": mid, "tool_call": True}},
                }
            },
            "model": f"kilo/{mid}",
            "permission": {"edit": "allow", "bash": "allow", "webfetch": "allow"},
        }
        with open(os.path.join(cfg_dir, "opencode.json"), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.environ["OPENAI_API_BASE"] = PROXY_BASE
    os.environ["OPENAI_BASE_URL"] = PROXY_BASE
    os.environ["OPENAI_API_KEY"] = "mk-local"
    return True


def check_engine():
    # Fixed vs Nadir: start the local gateway proxy BEFORE running the CLI check
    start_proxy()
    if not write_engine_config():
        return 1
    cmd = engine_command("Say READY in one word.")
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    print(p.stdout[-1000:], flush=True)
    return p.returncode


def engine_command(prompt_text):
    mid = model_id(MODEL)
    if ENGINE == "aider" and shutil.which("aider"):
        return ["aider", "--yes-always", "--no-auto-commits", "--model", f"openai/{mid}", "--message", prompt_text]
    if ENGINE == "qwen" and shutil.which("qwen"):
        return ["qwen", "--yolo", "-p", prompt_text]
    if ENGINE == "pi" and shutil.which("pi"):
        return ["pi", "--print", prompt_text]
    if ENGINE == "continue" and shutil.which("cn"):
        return ["cn", "-p", prompt_text]
    if ENGINE == "mini" and shutil.which("mini"):
        return ["mini", "--model", f"openai/{mid}", "--task", prompt_text, "--yolo"]
    # Default: OpenCode JSON event output
    cmd = ["opencode", "run", "--format", "json", "-m", f"kilo/{mid}"]
    if MODE == "plan":
        cmd += ["--agent", "plan"]
    cmd.append(prompt_text)
    return cmd


# ---------------------------------------------------------------------------
# Workspace Save & Push to main
# ---------------------------------------------------------------------------
def save_to_main():
    try:
        subprocess.run(["git", "config", "user.name", "MK Agent"], check=False)
        subprocess.run(["git", "config", "user.email", "mk-agent@users.noreply.github.com"], check=False)
        if os.path.isdir(".mk/s"):
            shutil.rmtree(".mk/s", ignore_errors=True)
        st = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True)
        if not (st.stdout or "").strip():
            return 0, False
        subprocess.run(["git", "add", "-A"], check=True)
        subprocess.run(["git", "reset", "HEAD", "--", ".mk/s"], check=False)
        st2 = subprocess.run(["git", "diff", "--cached", "--name-only"], capture_output=True, text=True)
        if not (st2.stdout or "").strip():
            return 0, False
        subprocess.run(["git", "commit", "-m", f"mk-agent: {TASK[:65] or SESS}"], check=True)
        subprocess.run(["git", "fetch", "--unshallow", "origin", "main"], capture_output=True)
        for _ in range(5):
            subprocess.run(["git", "fetch", "origin", "main"], check=False)
            rb = subprocess.run(["git", "rebase", "-X", "ours", "origin/main"], capture_output=True)
            if rb.returncode != 0:
                subprocess.run(["git", "rebase", "--abort"], check=False)
            ps = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
            if ps.returncode == 0:
                return 0, True
            time.sleep(2)
        return 1, False
    except Exception as e:
        print(f"[mk-cloud] git save error: {e}", flush=True)
        return 1, False


# ---------------------------------------------------------------------------
# Main Execution
# ---------------------------------------------------------------------------
def build_full_prompt(hist_text):
    head = (
        "You are MK Agent, developed by Developer Taha 'MAKSIM' (+963 954 294 370). "
        "Work directly on the repository files, deliver complete working code, and never use emoji.\n"
    )
    if hist_text:
        return f"{head}\nPrevious conversation turns:\n{hist_text}\n\nCurrent request:\n{TASK}"
    return f"{head}\nRequest:\n{TASK}"


def main():
    if "--setup" in sys.argv:
        sys.exit(setup_engine())
    if "--check" in sys.argv:
        sys.exit(check_engine())

    bus = Bus()
    bus.phase = "setup"
    bus.emit("msg", f"Starting MK Cloud Agent ({ENGINE} / {model_id(MODEL)})", force=True)

    start_proxy()
    write_engine_config()

    hist_text = bus.read_history()
    full_prompt = build_full_prompt(hist_text)
    cmd = engine_command(full_prompt)
    is_opencode_json = cmd[0] == "opencode" and "--format" in cmd

    bus.phase = "running"
    bus.flush(force=True)

    final_parts = []
    raw_lines = []
    rc = 0
    t0 = time.time()

    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in proc.stdout:
            if time.time() - t0 > AGENT_TIMEOUT:
                proc.kill()
                bus.emit("msg", "Task reached cloud timeout limit.", force=True)
                rc = 124
                break
            s = line.strip()
            if not s:
                continue
            print(s, flush=True)
            if is_opencode_json and s.startswith("{"):
                try:
                    ev = json.loads(s)
                    etype = ev.get("type") or ""
                    part = ev.get("part") or {}
                    if etype == "text" or part.get("type") == "text":
                        txt = ev.get("text") or part.get("text") or ""
                        if txt:
                            final_parts.append(txt)
                            bus.stream_text += txt
                            bus.flush()
                    elif etype == "reasoning" or part.get("type") == "reasoning":
                        rtxt = ev.get("text") or part.get("text") or ""
                        if rtxt:
                            bus.emit("think", rtxt[:300])
                    elif etype in ("tool_use", "tool") or part.get("type") == "tool":
                        tname = part.get("tool") or ev.get("tool") or "tool"
                        st = part.get("state") or {}
                        inp = st.get("input") or {}
                        desc = inp.get("description") or inp.get("command") or inp.get("filePath") or tname
                        bus.emit("cmd", f"{tname}: {desc}")
                    elif etype == "error":
                        bus.emit("msg", str(ev.get("error") or s), force=True)
                    continue
                except Exception:
                    pass
            raw_lines.append(s)
            bus.stream_text = "\n".join(raw_lines[-60:])
            bus.emit("cmd", s[:240])
        proc.wait(timeout=30)
        if rc == 0:
            rc = proc.returncode or 0
    except Exception as e:
        rc = 1
        raw_lines.append(f"Runner error: {e}")

    reply_text = ("\n".join(final_parts).strip() or "\n".join(raw_lines[-80:]).strip() or "Completed.")
    push_exit, saved = save_to_main()
    bus.append_history(TASK, reply_text)

    bus.phase = "done"
    bus.emit("done", "Finished", force=True)
    # Single clean reply.json write (fixed duplicate write bug)
    bus.put_json(REPLY_PATH, {
        "sess": SESS,
        "status": "ok" if rc == 0 else "error",
        "exit": rc,
        "push_exit": push_exit,
        "saved": saved,
        "engine": ENGINE,
        "model": MODEL,
        "text": reply_text,
        "ended": int(time.time() * 1000),
    }, force=True)
    sys.exit(0 if rc == 0 else rc)


if __name__ == "__main__":
    main()
