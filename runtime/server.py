#!/usr/bin/env python3
"""Run the single-user local app; never exposes the data folder as a web root."""
import argparse
import base64
import hashlib
import ipaddress
import contextlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
import zipfile

from storage import Archive, Folder, MAX_ARCHIVE, Store, encode, decode, WriteConflict, write_version, write_versions
import import_sources
import photo_preparation
import detail_preparation
import deleted_pieces
from background_removal import settings as background_settings, remove_background, alternate_model_enabled
from thumbnails import ThumbnailCache
from catalog_photos import CatalogPhotos
from places import lookup as lookup_places
from weather import lookup as lookup_weather, forecast as lookup_sky_weather
import oracle_context
from assistant_import import setup_info as import_setup_info, saved_status as import_saved_status, readiness as import_readiness

ROOT = Path(__file__).resolve().parents[1]


def quiz_photo_files():
    folder = ROOT / 'app/assets/quiz-photos'
    sheets = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    files = {}
    for sheet in sheets.values():
        name = sheet['file']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]+\.webp', name):
            raise ValueError('Invalid quiz photo sheet filename')
        path = folder / name
        if not path.is_file() or path.is_symlink():
            raise ValueError('Missing quiz photo sheet')
        files[name] = path
    return files


def safe_json(value):
    return encode(value).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


def content_policy(page=None):
    # Authorize only the exact inline blocks we serve, not imported event handlers.
    hashes = []
    if page is not None:
        for script in re.findall(r'<script\b[^>]*>(.*?)</script\s*>', page, re.S | re.I):
            hashes.append("'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'")
    return "default-src 'self'; script-src 'self' " + ' '.join(hashes) + "; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"


def render_app(store, token, *, thumbnails=False, catalog=None):
    state = store.state()
    photo_urls = None
    if catalog is not None:
        try:
            photo_urls = catalog.refresh(state['base']['bundles'])
        except (OSError, ValueError):
            pass  # Keep the original bundle path usable if the cache is unavailable.
    html = (ROOT / 'app/closet-lint.html').read_text(encoding='utf-8')
    for key in ('catalog', 'tags', 'bundles', 'pubdata'):
        value = state['base'].get(key, {}) if key != 'pubdata' else {}
        if key == 'bundles' and photo_urls is not None:
            value = []
        pattern = r'(<script\b[^>]*\bid="' + key + r'"[^>]*>).*?(</script>)'
        html, count = re.subn(pattern, lambda m: m[1] + safe_json(value) + m[2], html, count=1, flags=re.S)
        if count != 1:
            raise ValueError('App is missing its data boundary')
    config = {'token': token, 'board': state['board'], 'instance': state['instance'], 'demo': state['collections']['profile'].get('demo', {}).get('synthetic') is True, 'thumbnails': thumbnails, 'hosted': bool(os.environ.get('CLOSETLINT_ORIGIN'))}
    config['alternateBackgroundModel'] = alternate_model_enabled(store.folder)
    config.update(writeProtocol=1, atomicWear=True, permanentDeletion=True, missingVersion=write_version(None), boardVersion=write_version(state['board']))
    if photo_urls is not None:
        config['catalogPhotos'] = photo_urls
    return html.replace('</head>', '<script>window.ClosetLintLocal=' + safe_json(config) + ';</script><script src="/runtime.js"></script></head>')


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, port, store, host="127.0.0.1", *, bind_and_activate=True):
        self.host = host
        self.store = store
        self.token = secrets.token_urlsafe(32)
        self.tickets = {}
        self.mutation_lock = threading.RLock()
        self.background_slot = threading.BoundedSemaphore(1)
        self.slots = threading.BoundedSemaphore(8)
        self.pending = threading.BoundedSemaphore(32)
        super().__init__((host, port), Handler, bind_and_activate=bind_and_activate)
        self.catalog = CatalogPhotos(store)
        try:
            self.catalog.refresh(store.state()['base']['bundles'])
        except (OSError, ValueError):
            pass
        self.thumbnails = ThumbnailCache(store, self.catalog)
        self.thumbnails.start()

    def server_close(self):
        if hasattr(self, 'thumbnails'):
            self.thumbnails.close()
        super().server_close()

    def get_request(self):
        connection, address = super().get_request()
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        connection.settimeout(30)
        return connection, address

    def process_request(self, request, client_address):
        if not self.pending.acquire(blocking=False):
            try:
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nRetry-After: 1\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.pending.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.pending.release()


class Handler(BaseHTTPRequestHandler):
    server_version = 'ClosetLintLocal/1'
    protocol_version = 'HTTP/1.1'

    def parse_request(self):
        if not super().parse_request():
            return False
        # Idle/preconnected sockets must not occupy active request slots.
        slot = getattr(self.server, 'slots', None)
        if slot is not None:
            slot.acquire()
            self.active_slot = slot
        return True

    def handle_one_request(self):
        self.active_slot = None
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # Browsers cancel images and reset idle keep-alive sockets during navigation.
            self.close_connection = True
        finally:
            if self.active_slot is not None:
                self.active_slot.release()
                self.active_slot = None

    def log_message(self, fmt, *args):
        # Do not print URLs, record IDs, bodies or personal data.
        pass

    def send_data(self, status, data, mime='application/json', extra=None, *, cache_control='no-store'):
        if isinstance(data, (dict, list)):
            data = encode(data).encode()
        elif isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        if status >= 400:
            # Rejected upload bodies may be unread; never parse them as another request.
            self.close_connection = True
            self.send_header('Connection', 'close')
        self.send_header('Content-Type', mime)
        if status != 304:
            self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', cache_control)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Referrer-Policy', 'no-referrer')
        page = data.decode('utf-8') if mime.startswith('text/html') else None
        self.send_header('Content-Security-Policy', content_policy(page))
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def allowed(self, *, token=False):
        port = self.server.server_address[1]
        host = self.headers.get('Host', '')
        if host not in (f'localhost:{port}', f'127.0.0.1:{port}', f'{self.server.host}:{port}'):
            return False
        origin = self.headers.get('Origin')
        if origin is not None and origin != 'http://' + host:
            return False
        site = self.headers.get('Sec-Fetch-Site')
        if site not in (None, 'same-origin', 'none'):
            # Browser extensions and links may initiate a top-level visit from
            # another origin. Only the app document may be opened this way;
            # API and photo requests still require a same-origin context.
            if not (self.command == 'GET' and urlsplit(self.path).path == '/'
                    and site in ('same-site', 'cross-site') and origin is None
                    and self.headers.get('Sec-Fetch-Mode') == 'navigate'
                    and self.headers.get('Sec-Fetch-Dest') == 'document'):
                return False
        return not token or secrets.compare_digest(self.headers.get('X-ClosetLint-Token', ''), self.server.token)

    def body_length(self, limit):
        if self.headers.get('Transfer-Encoding') is not None or len(self.headers.get_all('Content-Length', [])) != 1:
            raise ValueError('Use one explicit upload length')
        try:
            size = int(self.headers.get('Content-Length', '-1'))
        except ValueError:
            raise ValueError('Invalid upload length')
        if not 0 <= size <= limit:
            raise ValueError('Upload is too large or has no length')
        return size

    def body(self, limit):
        size = self.body_length(limit)
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError('Incomplete upload')
        return data

    def do_GET(self):
        path = urlsplit(self.path).path
        if not self.allowed(token=path.startswith('/api/')):
            self.send_data(403, {'error': 'This local app only accepts its own browser requests.'})
            return
        try:
            if path == '/':
                cache = getattr(self.server, 'thumbnails', None)
                self.send_data(200, render_app(self.server.store, self.server.token, thumbnails=bool(cache and cache.enabled), catalog=getattr(self.server, 'catalog', None)), 'text/html; charset=utf-8')
            elif path == '/runtime.js':
                self.send_data(200, (ROOT / 'runtime/browser.js').read_bytes(), 'text/javascript; charset=utf-8')
            elif path.startswith('/assets/quiz-photos/'):
                photo = quiz_photo_files().get(path[len('/assets/quiz-photos/'):])
                if photo is None:
                    self.send_data(404, {'error': 'Not found'})
                    return
                data = photo.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                etag = '"quiz-' + digest + '"'
                candidates = [v.strip().removeprefix('W/') for v in self.headers.get('If-None-Match', '').split(',')]
                unchanged = etag in candidates or '*' in candidates
                version = parse_qs(urlsplit(self.path).query).get('v')
                cache = 'private, max-age=31536000, immutable' if version == [digest[:16]] else 'private, no-cache'
                self.send_data(304 if unchanged else 200, b'' if unchanged else data,
                               'image/webp', {'ETag': etag}, cache_control=cache)
            elif path == '/api/photos/background-status':
                self.send_data(200, {'available': background_settings(self.server.store.folder) is not None, 'alternateModel': alternate_model_enabled(self.server.store.folder)})
            elif path == '/api/details/prepare':
                query = parse_qs(urlsplit(self.path).query)
                args = (self.server.store, query.get('instance', [''])[0], query.get('request', [''])[0])
                with self.server.mutation_lock:
                    try:
                        self.send_data(200, detail_preparation.check(*args) if query.get('check') == ['1'] else detail_preparation.info(*args))
                    except ValueError as error:
                        self.send_data(400, {'error': str(error)})
            elif path == '/api/photos/prepare':
                query = parse_qs(urlsplit(self.path).query)
                args = (self.server.store, query.get('instance', [''])[0], query.get('request', [''])[0])
                with self.server.mutation_lock:
                    if query.get('list') == ['1']:
                        try:
                            self.send_data(200, photo_preparation.recent(self.server.store, args[1]))
                        except ValueError as error:
                            self.send_data(400, {'error': str(error)})
                    elif query.get('download'):
                        self.send_data(200, photo_preparation.source_zip(*args), 'application/zip', {'Content-Disposition': 'attachment; filename="closetlint-photo-sources.zip"'})
                    elif query.get('piece'):
                        mime, data = photo_preparation.image(*args, query['piece'][0], query.get('prepared') == ['1'])
                        self.send_data(200, data, mime)
                    else:
                        try:
                            self.send_data(200, photo_preparation.info(*args))
                        except ValueError as error:
                            self.send_data(400, {'error': str(error)})
            elif path == '/api/import/sources':
                query = parse_qs(urlsplit(self.path).query)
                with self.server.mutation_lock:
                    try:
                        args = (self.server.store, query.get('instance', [''])[0], query.get('batch', [''])[0])
                        if query.get('id'):
                            mime, data = import_sources.contents(*args, query['id'][0])
                            self.send_data(200, data, mime, {'Content-Disposition': 'attachment'})
                        else:
                            self.send_data(200, import_sources.get(*args))
                    except ValueError as error:
                        self.send_data(400, {'error': str(error)})
            elif path == '/api/oracle/access':
                query = parse_qs(urlsplit(self.path).query)
                self.send_data(200, oracle_context.access_info(self.server.store.folder, query.get('instance', [''])[0]))
            elif path == '/api/import/setup':
                query = parse_qs(urlsplit(self.path).query)
                self.send_data(200, import_setup_info(self.server.store, query.get('batch', [''])[0]))
            elif path == '/api/import/status':
                query = parse_qs(urlsplit(self.path).query)
                try:
                    result = import_saved_status(self.server.store, query.get('instance', [''])[0], query.get('batch', [''])[0])
                except ValueError as error:
                    self.send_data(409, {'error': str(error)})
                    return
                result['ready'] = import_readiness(self.server.store.folder)['ready']
                result['setupVerified'] = result['setupVerified'] and result['ready']
                self.send_data(200, result)
            elif path == '/api/places':
                name = parse_qs(urlsplit(self.path).query).get('name', [''])[0]
                try:
                    self.send_data(200, lookup_places(name))
                except ValueError:
                    self.send_data(400, {'error': 'Enter a city or region, using 3 to 100 characters.'})
                except Exception:
                    self.send_data(502, {'error': 'City suggestions are unavailable. You can enter any destination.'})
            elif path == '/api/sky-weather':
                query = parse_qs(urlsplit(self.path).query)
                try:
                    self.send_data(200, lookup_sky_weather(query.get('latitude', [''])[0], query.get('longitude', [''])[0], query.get('date', [''])[0]))
                except (ValueError, TypeError):
                    self.send_data(400, {'error': 'Choose a valid city and today’s date.'})
                except Exception:
                    self.send_data(502, {'error': 'Today’s weather is unavailable. Try again later.'})
            elif path == '/api/weather':
                query = parse_qs(urlsplit(self.path).query)
                try:
                    self.send_data(200, lookup_weather(query.get('latitude', [''])[0], query.get('longitude', [''])[0]))
                except (ValueError, TypeError):
                    self.send_data(400, {'error': 'Weather data is unavailable for this destination. You can enter temperatures yourself.'})
                except Exception:
                    self.send_data(502, {'error': 'Weather lookup is unavailable. You can enter temperatures yourself.'})
            elif path == '/api/state':
                state = self.server.store.state()
                state['writeVersions'] = write_versions(state)
                state.pop('base')
                self.send_data(200, state)
            elif path == '/api/backup':
                with tempfile.TemporaryFile() as target:
                    with self.server.mutation_lock:
                        self.server.store.export(target)
                    target.seek(0)
                    self.send_data(200, target.read(), 'application/zip', {'Content-Disposition': 'attachment; filename="closetlint-full-backup.zip"'})
            elif path.startswith(('/_blob/', '/_thumb/', '/_catalog/', '/_catalog_thumb/')):
                asset_id = path.split('/', 2)[2]
                legacy = path.startswith(('/_catalog/', '/_catalog_thumb/'))
                catalog = getattr(self.server, 'catalog', None)
                cache = getattr(self.server, 'thumbnails', None)
                thumb = path.startswith(('/_thumb/', '/_catalog_thumb/'))
                preview = None
                if thumb and cache and hasattr(cache, 'get_ready'):
                    preview = cache.get_ready(('catalog-' if legacy else '') + asset_id)
                if preview is not None:
                    asset = ('image/webp', preview)
                elif legacy:
                    asset = catalog.asset(asset_id) if catalog else None
                else:
                    asset = self.server.store.asset(asset_id)
                if asset is None:
                    self.send_data(404, {'error': 'Photo not found'})
                else:
                    cache = getattr(self.server, 'thumbnails', None)
                    if thumb and cache and preview is None:
                        key = ('catalog-' if legacy else '') + asset_id
                        preview = (cache.wait_for(key, asset, timeout=getattr(self.server, 'thumbnail_wait', 0.9))
                                   if hasattr(cache, 'wait_for') else cache.get(key, asset))
                        if preview is not None:
                            asset = ('image/webp', preview)
                    # Revalidate private browser copies: a restore can replace
                    # bytes under an existing asset ID, unlike a normal upload.
                    etag = '"' + hashlib.sha256(asset[1]).hexdigest() + '"'
                    candidates = [value.strip().removeprefix('W/') for value in
                                  self.headers.get('If-None-Match', '').split(',')]
                    unchanged = etag in candidates or '*' in candidates
                    self.send_data(304 if unchanged else 200,
                                   b'' if unchanged else asset[1], asset[0],
                                   {'ETag': etag}, cache_control='private, no-cache')
            else:
                self.send_data(404, {'error': 'Not found'})
        except (ValueError, KeyError, zipfile.BadZipFile):
            self.send_data(400, {'error': 'The stored wardrobe or backup could not be read.'})
        except Exception:
            self.send_data(500, {'error': 'The local storage operation failed. Your data folder has not been published.'})

    def do_POST(self):
        self.mutate('POST')

    def do_PUT(self):
        self.mutate('PUT')

    def do_DELETE(self):
        self.mutate('DELETE')

    def mutate(self, method):
        if not self.allowed(token=True):
            self.send_data(403, {'error': 'This local app only accepts its own browser requests.'})
            return
        path = urlsplit(self.path).path
        try:
            if path == '/api/photos/remove-background' and method == 'POST':
                self.background_preview()
                return
            with self.server.mutation_lock:
                self.expire_tickets()
                match = re.fullmatch(r'/api/doc/([^/]+)/([^/]+)', path)
                if path == '/api/deleted-pieces' and method == 'POST':
                    data = decode(self.body(128 * 1024))
                    if not isinstance(data, dict):
                        raise ValueError('Review Deleted pieces first.')
                    action = data.get('action')
                    args = (self.server.store, data.get('instance', ''))
                    if action == 'inventory':
                        result = deleted_pieces.inventory(*args)
                    elif action == 'preview':
                        result = deleted_pieces.preview(*args, data.get('ids'))
                    elif action == 'delete':
                        result = deleted_pieces.apply(*args, data.get('ids'), data.get('token'), data.get('request'), data.get('confirm'))
                        cache = getattr(self.server, 'thumbnails', None)
                        if cache and hasattr(cache, 'discard'):
                            cache.discard(result['cacheIds'])
                        catalog = getattr(self.server, 'catalog', None)
                        if catalog:
                            catalog.invalidate()
                            with self.server.store.connect() as db:
                                catalog.refresh(self.server.store.meta(db, 'base')['bundles'])
                    else:
                        raise ValueError('Unknown deleted-piece action.')
                    self.send_data(200, result)
                elif path == '/api/oracle/prepare' and method == 'POST':
                    data = decode(self.body(9 * 1024 * 1024))
                    if not isinstance(data, dict):
                        raise ValueError('Prepare a scoped Oracle summary.')
                    self.send_data(200, oracle_context.prepare(self.server.store, data.get('instance', ''), data))
                elif path == '/api/details/prepare' and method == 'POST':
                    data = decode(self.body(1024 * 1024))
                    if not isinstance(data, dict):
                        raise ValueError('Choose existing pieces for title and tag suggestions.')
                    self.send_data(200, detail_preparation.create(self.server.store, data.get('instance', ''), data.get('request', ''), data.get('mode'), data.get('pieces')))
                elif path == '/api/photos/prepare' and method == 'POST':
                    data = decode(self.body(256 * 1024))
                    if not isinstance(data, dict):
                        raise ValueError('Choose existing pieces for a photo request.')
                    args = (self.server.store, data.get('instance', ''), data.get('request', ''))
                    action = data.get('action')
                    if action == 'create':
                        result = photo_preparation.create(*args, data.get('ids'), data.get('notes'))
                    elif action == 'check':
                        result = photo_preparation.review(*args)
                    elif action == 'save':
                        result = photo_preparation.apply(*args, data.get('token'), data.get('ids'))
                    else:
                        raise ValueError('Unknown photo action.')
                    self.send_data(200, result)
                elif path == '/api/photos/prepare/upload' and method == 'POST':
                    query = parse_qs(urlsplit(self.path).query)
                    args = (self.server.store, query.get('instance', [''])[0], query.get('request', [''])[0])
                    self.send_data(200, photo_preparation.receive(*args, self.body(photo_preparation.MAX_ZIP)))
                elif path == '/api/import/sources':
                    query = parse_qs(urlsplit(self.path).query)
                    args = (self.server.store, query.get('instance', [''])[0], query.get('batch', [''])[0])
                    if method == 'POST':
                        result = import_sources.upload(*args, query.get('id', [''])[0], query.get('name', [''])[0], self.body(import_sources.MAX_FILE))
                    elif method == 'PUT':
                        result = import_sources.update(*args, decode(self.body(256 * 1024)))
                    elif method == 'DELETE':
                        result = import_sources.remove(*args, query.get('id', [''])[0])
                    self.send_data(200, result)
                elif path == '/api/wear' and method == 'POST':
                    versions = self.server.store.commit_wear(decode(self.body(16 * 1024 * 1024)))
                    self.send_data(200, {'ok': True, 'versions': versions})
                elif match and method in ('PUT', 'DELETE'):
                    col, record_id = map(unquote, match.groups())
                    expected = self.headers.get('If-Match', '')
                    if not re.fullmatch(r'"[0-9a-f]{64}"', expected):
                        self.send_data(428, {'error': 'Refresh Closet Lint before saving. Keep this tab open '
                                                    'and copy any edits you want to keep into a fresh tab.'})
                        return
                    expected = expected[1:-1]
                    if method == 'PUT':
                        version = self.server.store.set_record(col, record_id, decode(self.body(2 * 1024 * 1024)), expected=expected)
                    else:
                        version = self.server.store.delete_record(col, record_id, expected=expected)
                    self.send_data(200, {'ok': True, 'version': version})
                elif path == '/api/board' and method == 'PUT':
                    expected = self.headers.get('If-Match', '')
                    if not re.fullmatch(r'"[0-9a-f]{64}"', expected):
                        self.send_data(428, {'error': 'Refresh Closet Lint before saving. Keep this tab open '
                                                    'to preserve your unsaved board.'})
                        return
                    version = self.server.store.set_board(decode(self.body(4 * 1024 * 1024)), expected=expected[1:-1])
                    self.send_data(200, {'ok': True, 'version': version})
                elif path == '/api/assets' and method == 'POST':
                    asset_id = self.server.store.upload(self.body(32 * 1024 * 1024))
                    cache = getattr(self.server, 'thumbnails', None)
                    if cache and hasattr(cache, 'enqueue'):
                        cache.enqueue(asset_id)
                    self.send_data(200, {'id': asset_id})
                elif path == '/api/restore/preview' and method == 'POST':
                    # Two previews maximum; discard the oldest before accepting another.
                    while len(self.server.tickets) >= 2:
                        oldest = min(self.server.tickets, key=lambda k: self.server.tickets[k][1])
                        self.server.tickets.pop(oldest)[0].unlink(missing_ok=True)
                    stage = self.server.store.folder / 'staging'
                    stage.mkdir(exist_ok=True, mode=0o700)
                    fd, filename = tempfile.mkstemp(dir=stage, suffix='.zip')
                    try:
                        with os.fdopen(fd, 'wb') as target:
                            remaining = self.body_length(MAX_ARCHIVE)
                            while remaining:
                                chunk = self.rfile.read(min(1024 * 1024, remaining))
                                if not chunk:
                                    raise ValueError('Incomplete upload')
                                target.write(chunk)
                                remaining -= len(chunk)
                        with contextlib.closing(Archive(filename)) as archive:
                            summary = archive.summary
                        ticket = secrets.token_urlsafe(24)
                        self.server.tickets[ticket] = (Path(filename), time.monotonic())
                        self.send_data(200, {'ticket': ticket, 'summary': summary})
                    except BaseException:
                        Path(filename).unlink(missing_ok=True)
                        raise
                elif path == '/api/restore/apply' and method == 'POST':
                    data = decode(self.body(4096))
                    if not isinstance(data, dict):
                        raise ValueError('Invalid restore confirmation')
                    if not isinstance(data.get('ticket'), str) or data.get('confirm') != 'replace-wardrobe':
                        raise ValueError('Restore requires explicit replacement confirmation')
                    ticket = self.server.tickets.pop(data.get('ticket'), None)
                    if not ticket:
                        raise ValueError('Restore preview has expired. Choose the backup again.')
                    try:
                        with contextlib.closing(Archive(ticket[0])) as archive:
                            recovery = self.server.store.restore(archive, replace=True)
                        if getattr(self.server, 'catalog', None):
                            self.server.catalog.invalidate()
                        cache = getattr(self.server, 'thumbnails', None)
                        if cache and hasattr(cache, 'refresh'):
                            cache.refresh()
                        self.send_data(200, {'ok': True, 'recoverySaved': bool(recovery)})
                    finally:
                        ticket[0].unlink(missing_ok=True)
                elif path == '/api/restore/cancel' and method == 'POST':
                    data = decode(self.body(4096))
                    if not isinstance(data, dict) or not isinstance(data.get('ticket'), str):
                        raise ValueError('Invalid restore ticket')
                    ticket = self.server.tickets.pop(data['ticket'], None)
                    if ticket:
                        ticket[0].unlink(missing_ok=True)
                    self.send_data(200, {'ok': True})
                else:
                    self.send_data(404, {'error': 'Not found'})
        except WriteConflict as error:
            self.send_data(409, {'error': str(error), 'code': 'stale-edit'})
        except (ValueError, KeyError, zipfile.BadZipFile, UnicodeError) as error:
            # Validation messages are authored by this service, never record contents.
            message = str(error) if isinstance(error, ValueError) and not isinstance(error, (json.JSONDecodeError, UnicodeError)) else 'Invalid backup or request data'
            self.send_data(400, {'error': message})
        except Exception:
            self.send_data(500, {'error': 'The local storage operation failed. Existing records were not partially restored.'})

    def background_preview(self):
        # Reading a request, running inference, and sending its result must not
        # hold the wardrobe write lock. Only one model may run at a time.
        data = decode(self.body(4096))
        if not isinstance(data, dict):
            raise ValueError('Choose a saved photo first.')
        if not self.server.background_slot.acquire(blocking=False):
            self.send_data(429, {'error': 'Background removal is already running. Wait for it to finish, then try again.'},
                           extra={'Retry-After': '1'})
            return
        try:
            with self.server.mutation_lock:
                asset, model = self.background_source(data)
            result = remove_background(self.server.store.folder, asset[1], model)
            with self.server.mutation_lock:
                current, current_model = self.background_source(data)
                if current != asset or current_model != model:
                    raise ValueError('The source photo changed while background removal was running. Review it and try again.')
        finally:
            self.server.background_slot.release()
        self.send_data(200, result, 'image/png', extra={'X-ClosetLint-Background-Model': model})

    def background_source(self, data):
        photo_id = data.get('photoId')
        if not isinstance(photo_id, str):
            raise ValueError('Choose a saved photo first.')
        asset = self.server.store.asset(photo_id)
        if not asset or not asset[0].startswith('image/'):
            raise ValueError('Photo not found. Your original is unchanged.')
        model = 'u2net'
        piece_id = data.get('pieceId')
        if piece_id is not None:
            if not isinstance(piece_id, str) or not piece_id or len(piece_id) > 200:
                raise ValueError('Choose an existing piece first.')
            item = photo_preparation.piece(self.server.store.state(), piece_id)
            photos = item.get('photos', [])
            if photo_id != item.get('photoId') and not any(p.get('photoId') == photo_id for p in photos):
                raise ValueError('This photo no longer belongs to the selected piece.')
            if any(p.get('photoId') == photo_id and p.get('kind') == 'carelabel' for p in photos):
                raise ValueError('Choose a product photo, not a care label.')
            if item.get('meta') in ('Jewelry', 'Glasses', 'Eyewear'):
                model = 'isnet-general-use'
        requested_model = data.get('model')
        if requested_model is not None:
            if not alternate_model_enabled(self.server.store.folder):
                raise ValueError('Alternate model retry is not enabled on this installation.')
            if requested_model not in ('u2net', 'isnet-general-use') or not piece_id:
                raise ValueError('Choose a supported background removal model and an existing piece.')
            model = requested_model
        return asset, model

    def expire_tickets(self):
        for ticket, (filename, created) in list(self.server.tickets.items()):
            if time.monotonic() - created > 900:
                self.server.tickets.pop(ticket)
                filename.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, required=True, help='Private data folder outside the source repository')
    parser.add_argument('--port', type=int, default=6684)
    parser.add_argument('--lan-ip', help='Opt in to trusted Wi-Fi access: this laptop’s private IPv4 address')
    parser.add_argument('--import-folder', type=Path, help='Verified legacy folder with backup.json, index.html and _blob/')
    parser.add_argument('--prepare-only', action='store_true', help='Import/verify without opening a network port')
    parser.add_argument('--export-backup', type=Path, help='Write a complete backup ZIP before exiting or serving')
    args = parser.parse_args()
    if args.data.resolve().is_relative_to(ROOT):
        parser.error('Keep the private data folder outside the source repository.')
    host = args.lan_ip or '127.0.0.1'
    if args.lan_ip:
        try:
            address = ipaddress.IPv4Address(host)
            if not address.is_private or address.is_loopback or address.is_unspecified or address.is_link_local:
                raise ValueError()
        except ValueError:
            parser.error('--lan-ip must be the laptop’s private Wi-Fi IPv4 address.')
    os.umask(0o077)
    store = Store(args.data)
    if args.import_folder:
        source = Folder(args.import_folder)
        store.restore(source)  # Refuse to replace a nonempty instance from a routine start command.
        print('Imported a copy:', encode(source.summary))
    if args.export_backup:
        if args.export_backup.exists():
            parser.error('Export target already exists; choose a new filename.')
        print('Backup exported:', encode(store.export(args.export_backup)))
    report = store.verification()
    report.pop('assetHashes')
    print('Storage verification:', encode(report))
    if not args.prepare_only:
        server = LocalServer(args.port, store, host)
        print(f'Open http://{host}:{server.server_address[1]}/. Stop with Ctrl+C.', flush=True)
        if args.lan_ip:
            print('LAN mode: no login required. Use one editing device at a time.', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__ == '__main__':
    main()
