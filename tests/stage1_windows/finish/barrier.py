"""Stop a dedicated test client at a selected boundary of its own lab request."""
import base64
import contextlib
import http.client
import http.server
import json
import threading

class Boundary:
    def __init__(self, batch, device, suffix, nth, committed):
        self.batch, self.device, self.suffix = batch, device, suffix
        self.nth, self.committed = nth, committed
        self.hit, self.release = threading.Event(), threading.Event()
        self.posts = []
        self.lock = threading.Lock()
        self.failed = False

    def serve(self, sock):
        b = self
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *args):
                pass

            def body(self):
                limit = 16 * 1024**2
                if self.headers.get('Transfer-Encoding', '').lower() != 'chunked':
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 <= size <= limit:
                        raise ValueError('request size')
                    return self.rfile.read(size)
                data = bytearray()
                while True:
                    n = int(self.rfile.readline(128).strip(), 16)
                    if not 0 <= n <= limit - len(data):
                        raise ValueError('chunk size')
                    data.extend(self.rfile.read(n))
                    if self.rfile.read(2) != b'\r\n':
                        raise ValueError('chunk framing')
                    if not n:
                        return bytes(data)

            def do_POST(self):
                if not self.path.startswith('/v2/'):
                    raise ValueError('lab path')
                raw = self.body()
                matched = self.path.endswith(b.suffix)
                if matched:
                    b.lock.acquire()
                try:
                    if b.hit.is_set():
                        b.release.wait(18)
                        self.close_connection = True
                        return
                    selected = matched and len(b.posts)+1 == b.nth
                    status = None
                    if not selected or b.committed:
                        with contextlib.closing(http.client.HTTPConnection(
                                '127.0.0.1', b.batch.relay_port, timeout=12)) as target:
                            target.request(self.command, self.path, raw,
                                           {'Content-Type':'application/json'})
                            response = target.getresponse()
                            status, payload = response.status, response.read()
                            content = response.getheader('Content-Type','application/json')
                    if matched:
                        encoded = json.loads(raw)['body_b64']
                        body = json.loads(base64.urlsafe_b64decode(encoded + '==='))
                        key = 'binding' if b.suffix == '/envelopes' else 'result'
                        b.posts.append(dict(id=body[key]['envelope_id'], status=status))
                    if selected:
                        b.hit.set()
                        if not b.release.wait(18):
                            b.failed = True
                        self.close_connection = True
                        return
                    self.send_response(status)
                    self.send_header('Content-Type',content)
                    self.send_header('Content-Length',str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                finally:
                    if matched:
                        b.lock.release()

            do_GET = do_POST
        try:
            with (self.batch.ctx.wrap_socket(sock, server_side=True)
                  if self.device in self.batch.phones or (self.device=='V-W' and self.batch.vm)
                  else contextlib.nullcontext(sock)) as stream:
                Handler(stream, None, None)
        except (ConnectionError, TimeoutError):
            if not self.hit.is_set():
                raise

