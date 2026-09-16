"""✨ Improve (Ollama) branche sur prompt_improve.py (module commun de la famille
crispz) : directives, note de syntaxe {a|b|c}, think coupe, temperature, transport
(127.0.0.1, localhost reecrit, proxy systeme ignore). Contre un faux Ollama local.

Run: python tests/test_improve_wiring.py
"""
import os
import sys
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import prompt_improve  # noqa: E402
import c2c_ollama  # noqa: E402
import c2c_server  # noqa: E402


class _Ollama(BaseHTTPRequestHandler):
    reply = "Wide shot of {@Lea|@Sam} under the rain, cold light."
    last = None

    def log_message(self, *a):
        pass

    def _json(self, o, code=200):
        b = json.dumps(o).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._json({"models": [{"name": "llama3.2"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if "think" in body and body.get("model") == "old-model":
            return self._json({"error": "does not support thinking"}, 400)
        _Ollama.last = body
        self._json({"response": _Ollama.reply})


_SRV = ThreadingHTTPServer(("127.0.0.1", 0), _Ollama)
threading.Thread(target=_SRV.serve_forever, daemon=True).start()
PORT = _SRV.server_address[1]
URL = f"http://127.0.0.1:{PORT}"


def test_directives_travel_after_the_syntax_note():
    res = c2c_ollama.improve("{@Lea|@Sam} waits", {"url": URL}, directives="night scene")
    assert res["ok"], res
    sent = _Ollama.last["prompt"]
    assert prompt_improve.SYNTAX_NOTE in sent
    assert prompt_improve.DIRECTIVES_HEAD + "night scene" in sent
    assert sent.index(prompt_improve.SYNTAX_NOTE) < sent.index(prompt_improve.DIRECTIVES_HEAD)
    assert sent.endswith("Description:\n{@Lea|@Sam} waits")
    assert sent.startswith(c2c_ollama.INSTRUCTION)


def test_plain_text_gets_no_syntax_note_nor_directives():
    res = c2c_ollama.improve("@Sam waits", {"url": URL})
    assert res["ok"]
    sent = _Ollama.last["prompt"]
    assert prompt_improve.SYNTAX_NOTE not in sent
    assert prompt_improve.DIRECTIVES_HEAD not in sent


def test_think_off_temperature_and_keep_alive():
    c2c_ollama.improve("@Sam waits", {"url": URL})
    body = _Ollama.last
    assert body["think"] is False and body["keep_alive"] == 0
    assert body["options"]["temperature"] == 0.7
    c2c_ollama.improve("@Sam waits", {"url": URL, "temperature": 0.2, "keep_alive": "5m"})
    assert _Ollama.last["options"]["temperature"] == 0.2
    assert _Ollama.last["keep_alive"] == "5m"


def test_model_without_thinking_support_is_replayed_without_think():
    res = c2c_ollama.improve("@Sam waits", {"url": URL, "model": "old-model"})
    assert res["ok"] and "think" not in _Ollama.last


def test_dropped_variant_syntax_is_reported():
    old = _Ollama.reply
    _Ollama.reply = "Wide shot of @Lea under the rain."
    try:
        res = c2c_ollama.improve("{@Lea|@Sam} waits", {"url": URL})
    finally:
        _Ollama.reply = old
    assert res["ok"] and res["warnings"]
    assert "{a|b|c}" in res["warnings"][0]


def test_localhost_url_is_rewritten_and_works():
    st = c2c_ollama.models({"url": f"http://localhost:{PORT}"})
    assert st["ok"] and st["url"] == URL and st["models"] == ["llama3.2"]


def test_system_proxy_is_ignored():
    keys = ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")
    old = {k: os.environ.get(k) for k in keys}
    os.environ["HTTP_PROXY"] = os.environ["http_proxy"] = "http://127.0.0.1:9"
    os.environ.pop("NO_PROXY", None)
    os.environ.pop("no_proxy", None)
    try:
        assert c2c_ollama.models({"url": URL})["ok"]
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_op_improve_passes_the_directives():
    import tempfile
    import shutil
    import cz_comic as cc
    tmp = tempfile.mkdtemp(prefix="c2c_imp_")
    try:
        p = cc.new_project("S")
        cc.add_chapter(p, "Un")
        cc.save_project(p, tmp)
        studio = c2c_server.Studio(tmp, {"engines": {}, "ollama": {"url": URL}})
        res = studio.op_improve({"text": "@Sam waits", "directives": "in black and white"})
        assert res["ok"]
        assert prompt_improve.DIRECTIVES_HEAD + "in black and white" in _Ollama.last["prompt"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ollama_down_is_a_clean_error():
    res = c2c_ollama.improve("@Sam waits", {"url": "http://127.0.0.1:9", "model": "m"})
    assert res["ok"] is False and "Ollama" in res["error"]


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"OK {fn.__name__}")
    print(f"All {len(tests)} improve wiring tests passed.")
    _SRV.shutdown()
