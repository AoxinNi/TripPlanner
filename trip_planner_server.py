#!/usr/bin/env python3
"""Static + LLM-proxy server for trip_planner_agent.html.

The browser cannot read agent_config.py or call the model endpoint directly
(CORS + the API key must stay server-side). This tiny stdlib server is the
bridge: it imports agent_config.py so the model configuration lives in exactly
one place, serves the page and the three datasets, and forwards chat requests
to the configured OpenAI-compatible endpoint with the API key injected.

Run:  python trip_planner_server.py
Then open http://localhost:8800/
"""
import json
import os
import sys
from http import client as http_client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import agent_config  # noqa: E402  -- DEFAULT_API_KEY / DEFAULT_BASE_URL / DEFAULT_MODEL
import tools as tool_kit  # noqa: E402  -- external API/MCP tool implementations + registry

HTML_FILE = os.path.join(ROOT, "trip_planner_agent.html")
UNIFIED_FILE = os.path.join(ROOT, "trip_planner_unified.html")
DATA_DIR = os.path.join(ROOT, "data")
PORT = int(os.environ.get("TRIP_PLANNER_PORT", "8800"))

# Parse the OpenAI-compatible base URL once (e.g. https://kuaipao.ai/v1).
_base = urlparse(agent_config.DEFAULT_BASE_URL)
LLM_HOST = _base.hostname
LLM_USE_TLS = _base.scheme == "https"
LLM_PORT = _base.port or (443 if LLM_USE_TLS else 80)
LLM_CHAT_PATH = (_base.path.rstrip("/") or "") + "/chat/completions"

# Only these files under data/ may be served.
ALLOWED_DATA = {
    "operation_ontology.json",
    "data_ontology.json",
    "unified_view.json",
    "hangzhou_family_kg.json",
}


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.0 keeps things simple: every response is delimited by connection
    # close, which is exactly what we want for the streaming proxy below.
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):  # quieter console
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---------------------------------------------------------------- helpers
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "content-type")

    def _send_bytes(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status, obj):
        self._send_bytes(status, "application/json; charset=utf-8",
                         json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    # ---------------------------------------------------------------- routing
    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path

        if path in ("/", "/trip_planner_agent.html"):
            self._serve_file(HTML_FILE, "text/html; charset=utf-8")
            return

        if path == "/trip_planner_unified.html":
            self._serve_file(UNIFIED_FILE, "text/html; charset=utf-8")
            return

        if path == "/config":
            # Expose only what the UI needs to display — never the API key.
            self._send_json(200, {
                "model": agent_config.DEFAULT_MODEL,
                "base_url": agent_config.DEFAULT_BASE_URL,
            })
            return

        if path == "/api/tools":
            # Human-readable catalog of every registered external tool.
            self._send_json(200, {"tools": tool_kit.list_tools()})
            return

        if path == "/api/tools/schemas":
            # OpenAI-style function definitions the UI passes as `tools=[...]`.
            self._send_json(200, {"tools": tool_kit.openai_tool_schemas()})
            return

        if path.startswith("/data/"):
            name = path[len("/data/"):]
            if name in ALLOWED_DATA:
                self._serve_file(os.path.join(DATA_DIR, name),
                                 "application/json; charset=utf-8")
            else:
                self._send_json(404, {"error": "data file not allowed"})
            return

        self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/v1/chat/completions":
            self._proxy_chat()
        elif path == "/api/tool/call":
            self._tool_call()
        else:
            self._send_json(404, {"error": "not found"})

    # --------------------------------------------------------- tool execution
    def _tool_call(self):
        """Execute one registered tool. Body: {slug? | name?, arguments?}.

        The browser LLM returns tool_calls with the ASCII `slug`; an agent
        reading the operation ontology may instead use the Chinese `name`.
        """
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid JSON"})
            return
        args = body.get("arguments") or {}
        if not isinstance(args, dict):
            self._send_json(400, {"error": "arguments must be an object"})
            return
        try:
            if body.get("slug"):
                result = tool_kit.call_by_slug(body["slug"], args)
            elif body.get("name"):
                result = tool_kit.call_tool(body["name"], **args)
            else:
                self._send_json(400, {"error": "missing 'slug' or 'name'"})
                return
        except KeyError as exc:
            self._send_json(404, {"ok": False, "error": str(exc)})
            return
        except TypeError as exc:  # bad/missing arguments for the tool
            self._send_json(400, {"ok": False, "error": "bad arguments: %s" % exc})
            return
        self._send_json(200, result)

    # ---------------------------------------------------------------- actions
    def _serve_file(self, file_path, content_type):
        try:
            with open(file_path, "rb") as fh:
                body = fh.read()
        except FileNotFoundError:
            self._send_json(404, {"error": "file not found: %s" % os.path.basename(file_path)})
            return
        self._send_bytes(200, content_type, body)

    def _proxy_chat(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send_json(400, {"error": "request body is not valid JSON"})
            return

        # agent_config.py is the single source of truth for the model.
        payload.setdefault("model", agent_config.DEFAULT_MODEL)
        streaming = bool(payload.get("stream"))
        body = json.dumps(payload).encode("utf-8")

        conn_cls = http_client.HTTPSConnection if LLM_USE_TLS else http_client.HTTPConnection
        conn = conn_cls(LLM_HOST, LLM_PORT, timeout=120)
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer %s" % agent_config.DEFAULT_API_KEY,
            # Tool-call rounds run non-streaming (stream:false) so the JSON
            # message.tool_calls is returned whole; only the final answer streams.
            "Accept": "text/event-stream" if streaming else "application/json",
        }
        try:
            conn.request("POST", LLM_CHAT_PATH, body=body, headers=headers)
            upstream = conn.getresponse()
        except Exception as exc:  # network/DNS/TLS failure
            self._send_json(502, {"error": "upstream connection failed: %s" % exc})
            conn.close()
            return

        self.send_response(upstream.status)
        self.send_header("Content-Type", upstream.getheader("Content-Type", "application/json"))
        self._cors()
        self.end_headers()
        try:
            while True:
                chunk = upstream.read1(8192)  # read1 forwards data as it arrives (real streaming)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # client navigated away mid-stream
        finally:
            conn.close()


def main():
    if not os.path.exists(HTML_FILE):
        print("warning: %s not found yet" % HTML_FILE)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("Trip Planner Agent server on http://localhost:%d/" % PORT)
    print("  model    : %s" % agent_config.DEFAULT_MODEL)
    print("  LLM proxy: POST /v1/chat/completions -> %s%s"
          % (agent_config.DEFAULT_BASE_URL.rstrip("/"), "/chat/completions"))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
        server.shutdown()


if __name__ == "__main__":
    main()
