"""Winter desktop launcher, Commander inbox and read-only task progress stream."""
import argparse
import json
import logging
import os
from pathlib import Path
import socket
import time
from urllib.parse import urlsplit, parse_qs, urlencode
from urllib.request import ProxyHandler, build_opener
import webbrowser

from runtime import ROOT, configure, initialize_local_stores

configure()
from news_api import Handler as NewsHandler, WinterServer
from winter_agents.coordinator import Coordinator


class DesktopServer(WinterServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        return super().server_bind()


class Handler(NewsHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if not self.local_request():
            return
        try:
            if path == "/":
                url = self.server.workbench.open()
                params = parse_qs(urlsplit(self.path).query)
                forwarding = {key: params[key][0] for key in ("conversation","edition","view") if key in params}
                self.send_response(303)
                self.send_header("Location", url + "/" + ("?" + urlencode(forwarding) if forwarding else ""))
                self.end_headers()
            elif path == "/news":
                self.send_bytes(200, (ROOT / "static/index.html").read_bytes(), "text/html; charset=utf-8")
            elif path in ("/api/health", "/health"):
                self.output({"service": "winter-commander", "installation": str(ROOT), "status": "ready"})
            elif path == "/.well-known/agent-card.json":
                self.output(self.server.a5.agent_card())
            elif path.startswith("/api/v1/bus/trace/"):
                self.output(self.server.a5.get_trace(path.rsplit("/", 1)[-1]))
            elif path == "/api/v1/conversations":
                self.output(self.server.a5.list_conversations())
            elif path.startswith("/api/v1/conversations/") and path.endswith("/messages"):
                self.output(self.server.a5.list_messages(path.split("/")[-2]))
            elif path.startswith("/api/v1/conversations/") and path.endswith("/jobs"):
                self.output(self.server.a5.list_jobs(path.split("/")[-2]))
            elif path.startswith("/api/v1/jobs/"):
                parts = path.rstrip("/").split("/")
                job = self.server.a5.get_job(parts[4])
                if not job:
                    self.output({"error":"找不到任務。"}, 404)
                elif parts[5:] == ["events"]:
                    self.output(self.server.a5.list_events(job["id"]))
                elif parts[5:] == ["stream"]:
                    self.stream_events(job["id"])
                elif len(parts) == 5:
                    self.output(job)
                else:
                    self.output({"error":"未知的任務操作。"}, 404)
            else:
                super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            return
        except (KeyError, ValueError, IndexError) as exc:
            self.output({"error":str(exc)}, 400)
        except Exception:
            logging.exception("GET failed: %s", path)
            self.output({"error":"請查看 Winter 的執行日誌。"}, 500)

    def stream_events(self, job_id):
        after = int(self.headers.get("Last-Event-ID") or parse_qs(urlsplit(self.path).query).get("after", ["0"])[0])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        while True:
            job = self.server.a5.get_job(job_id)
            for event in self.server.a5.list_events(job_id):
                if event["id"] > after:
                    after = event["id"]
                    self.wfile.write(f"id: {after}\nevent: progress\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()
            if job["status"] in ("completed", "failed", "interrupted"):
                self.wfile.write(f"event: result\ndata: {json.dumps(job, ensure_ascii=False)}\n\n".encode())
                return
            time.sleep(.35)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/api/v1/a2a/inbox", "/api/v1/conversations", "/api/v1/jobs"):
            return super().do_POST()
        if not self.local_request():
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= 300_000 or self.headers.get_content_type() != "application/json":
                return self.output({"error":"請提交大小合適的 JSON 物件。"}, 400)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("請提交 JSON 物件。")
            if path.endswith("/inbox"):
                self.output(self.server.a5.handle_incoming(body))
            elif path.endswith("/conversations"):
                self.output(self.server.a5.create_conversation(body.get("title")), 201)
            else:
                if "research_api_key" in body:
                    raise ValueError("研究連線不能寫入任務內容。")
                job = self.server.a5.submit(**body, research_api_key=self.headers.get("X-Winter-Research-Key"))
                self.output(job, 202)
        except (KeyError, ValueError, TypeError) as exc:
            self.output({"error":str(exc)}, 400)
        except Exception:
            logging.exception("POST failed: %s", path)
            self.output({"error":"請查看 Winter 的執行日誌。"}, 500)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--port", default=8766, type=int)
    parser.add_argument("--state-dir", type=Path, default=ROOT / "data/commander")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    (ROOT / "data").mkdir(exist_ok=True)
    logging.basicConfig(filename=ROOT / "data/winter.log", encoding="utf-8", level=logging.INFO)
    try:
        httpd = DesktopServer(args.port)
    except OSError:
        with build_opener(ProxyHandler({})).open(url + "/api/health", timeout=2) as response:
            health = json.load(response)
        if (health.get("service"), health.get("installation")) != ("winter-commander", str(ROOT)):
            raise RuntimeError("此連接埠已有另一個程式使用。")
        if args.open:
            webbrowser.open(url)
        return
    os.environ["WINTER_COMMANDER_URL"] = url
    with httpd:
        initialize_local_stores()
        httpd.a5 = Coordinator(args.state_dir.resolve())
        httpd.RequestHandlerClass = Handler
        try:
            if args.open:
                webbrowser.open(url)
            httpd.serve_forever()
        finally:
            httpd.a5.close()


if __name__ == "__main__":
    main()
