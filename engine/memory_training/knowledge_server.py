"""Loopback-only knowledge workbench; no remote service or cloud upload.

The HTTP layer has no dependency on the backtest engine. All knowledge mutations
go through KnowledgeStore; experiment artifacts are opened read-only by the
catalog. JSON routes deliberately do not accept filesystem paths.
"""
from __future__ import annotations

import base64
import binascii
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
from urllib.parse import parse_qs, unquote, urlsplit

from .experiment_catalog import ExperimentCatalog
from .knowledge_import import MAX_FILE_BYTES
from .knowledge_store import KnowledgeStore

MAX_REQUEST_BYTES = 30 * 1024 * 1024
WEB_ROOT = Path(__file__).with_name('web')
STATIC_FILES = {'/': ('index.html', 'text/html; charset=utf-8'),
                '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                '/styles.css': ('styles.css', 'text/css; charset=utf-8')}


class APIError(ValueError):
    def __init__(self, message, status=400, code='invalid_request'):
        super().__init__(message)
        self.status, self.code = status, code


class KnowledgeApplication:
    def __init__(self, root, db_path):
        self.root = Path(root).resolve()
        self.store = KnowledgeStore(db_path)
        self.catalog = ExperimentCatalog(self.root)
        self.csrf_token = secrets.token_urlsafe(32)

    def dispatch(self, method, target, body=None):
        """Return API data. Transport validates CSRF before calling mutations."""
        parts = urlsplit(target)
        path = parts.path
        query = parse_qs(parts.query)
        body = {} if body is None else body
        if not isinstance(body, dict):
            raise APIError('請提供 JSON 物件。')
        if method == 'GET' and path == '/api/bootstrap':
            return {'app_name': 'Early Winter · 研究知識庫', 'csrf_token': self.csrf_token,
                    'supported_formats': ['pdf', 'epub', 'txt', 'md'],
                    'max_upload_bytes': MAX_FILE_BYTES,
                    'local_only': True}
        if path == '/api/sources':
            if method == 'GET':
                return {'sources': self.store.list_sources()}
            if method == 'POST':
                encoded = body.get('data_base64')
                if not isinstance(encoded, str):
                    raise APIError('缺少上傳內容。')
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (ValueError, binascii.Error):
                    raise APIError('上傳內容編碼無效。') from None
                filename = body.get('filename', '')
                title = body.get('title', '')
                kind = body.get('kind', 'book')
                if not isinstance(filename, str) or not isinstance(title, str):
                    raise APIError('檔案名稱與標題必須是文字。')
                if len(filename) > 255 or len(title) > 300:
                    raise APIError('檔案名稱或標題過長。')
                if kind not in ('book', 'experience'):
                    raise APIError('不支援的知識類型。')
                return {'source': self.store.import_source(filename, data, title=title, kind=kind)}
        if path.startswith('/api/sources/'):
            rest = path[len('/api/sources/'):]
            segments = rest.split('/')
            source_id = unquote(segments[0])
            if len(segments) == 2 and segments[1] == 'deletion-preview' and method == 'GET':
                return self.store.deletion_preview(source_id)
            if len(segments) == 1:
                if method == 'GET':
                    return self.store.source_detail(source_id)
                if method == 'DELETE':
                    return self.store.delete_source(source_id)
        if path == '/api/memories' and method == 'GET':
            q = query.get('q', [''])[0]
            if len(q) > 1000:
                raise APIError('搜尋文字過長。')
            return {'memories': self.store.list_memories(query=q)}
        if path.startswith('/api/memories/'):
            segments = path[len('/api/memories/'):].split('/')
            try:
                memory_id = int(segments[0])
            except ValueError:
                raise APIError('記憶編號無效。') from None
            if len(segments) == 1 and method == 'GET':
                return self.store.memory_detail(memory_id)
            if len(segments) == 2 and segments[1] == 'evidence' and method == 'POST':
                experiment_id = body.get('experiment_id')
                if not isinstance(experiment_id, str):
                    raise APIError('請選擇實驗。')
                # Validate against the catalog, not an arbitrary caller path.
                self.catalog.detail(experiment_id)
                summary = body.get('summary', '')
                if not isinstance(summary, str) or not summary.strip() or len(summary) > 8000:
                    raise APIError('請填寫八千字以內的證據說明。')
                return self.store.add_evidence(memory_id, experiment_id,
                                               body.get('verdict'), summary)
        if path == '/api/experiments' and method == 'GET':
            return {'experiments': self.catalog.list_experiments()}
        if path.startswith('/api/experiments/') and method == 'GET':
            suffix = path[len('/api/experiments/'):]
            inspecting = suffix.endswith('/inspect')
            experiment_id = unquote(suffix[:-len('/inspect')] if inspecting else suffix)
            if inspecting:
                start, end = query.get('start', [''])[0], query.get('end', [''])[0]
                if not start or not end:
                    raise APIError('請選擇開始和結束日期。')
                result = self.catalog.inspect(experiment_id, start, end)
            else:
                result = self.catalog.detail(experiment_id)
            # Evidence is labelled as retrospective annotation, not fabricated
            # evidence that a historical strategy used a newly uploaded book.
            if hasattr(self.store, 'experiment_evidence'):
                result['knowledge_evidence'] = self.store.experiment_evidence(experiment_id)
            return result
        raise APIError('找不到此功能。', status=404, code='not_found')


def validate_request(headers, port, method, csrf_token):
    """Protect a localhost app against DNS rebinding and cross-site writes."""
    allowed = {f'127.0.0.1:{port}', f'localhost:{port}'}
    host = headers.get('Host', '')
    if host not in allowed:
        raise APIError('只允許本機存取。', 403, 'invalid_host')
    origin = headers.get('Origin')
    if origin and origin not in {'http://' + item for item in allowed}:
        raise APIError('請從本機工作台操作。', 403, 'invalid_origin')
    if method not in ('GET', 'HEAD'):
        if not secrets.compare_digest(headers.get('X-EW-CSRF', ''), csrf_token):
            raise APIError('頁面工作階段已失效，請重新整理。', 403, 'invalid_session')
        if headers.get('Content-Type', '').split(';', 1)[0].strip() != 'application/json':
            raise APIError('請使用 JSON 請求。', 415, 'invalid_content_type')


def make_handler(application):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'EarlyWinter/1'

        def log_message(self, format, *args):
            # Request paths and user-entered queries may contain private text.
            pass

        def respond(self, status, data, content_type='application/json; charset=utf-8'):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def handle_request(self):
            try:
                validate_request(self.headers, self.server.server_address[1],
                                 self.command, application.csrf_token)
                path = urlsplit(self.path).path
                if self.command in ('GET', 'HEAD') and path in STATIC_FILES:
                    filename, content_type = STATIC_FILES[path]
                    return self.respond(200, (WEB_ROOT / filename).read_bytes(), content_type)
                body = None
                if self.command not in ('GET', 'HEAD'):
                    if self.headers.get('Transfer-Encoding'):
                        raise APIError('不支援分段上傳。')
                    try:
                        length = int(self.headers.get('Content-Length', '0'))
                    except ValueError:
                        raise APIError('請求長度無效。') from None
                    if not 0 <= length <= MAX_REQUEST_BYTES:
                        raise APIError('檔案過大，請使用較小的檔案。', 413, 'too_large')
                    self.connection.settimeout(30)
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise APIError('上傳未完成。')
                    try:
                        body = json.loads(raw) if raw else {}
                    except (ValueError, UnicodeError):
                        raise APIError('請求不是有效的 JSON。') from None
                result = application.dispatch(self.command, self.path, body)
                self.respond(200, result)
            except APIError as error:
                self.respond(error.status, {'error': error.code, 'message': str(error)})
            except KeyError:
                self.respond(404, {'error': 'not_found', 'message': '找不到這筆資料，請重新整理。'})
            except (ValueError, FileNotFoundError) as error:
                self.respond(400, {'error': 'invalid_request', 'message': str(error)})
            except (sqlite3.Error, OSError):
                self.respond(503, {'error': 'storage_error', 'message': '資料目前無法存取；操作尚未確認完成，請稍後重試。'})
            except Exception:
                # Do not serialize tracebacks, file paths or model responses.
                self.respond(500, {'error': 'internal_error', 'message': '操作未完成。請檢查本機設定後重試。'})

        do_GET = handle_request
        do_HEAD = handle_request
        do_POST = handle_request
        do_DELETE = handle_request

    return Handler


def create_server(application, port=8765):
    server = ThreadingHTTPServer(('127.0.0.1', port), make_handler(application))
    server.daemon_threads = True
    return server
