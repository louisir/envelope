"""Private loopback TLS front end for the disposable HTTP replicas.

No system trust changes. Both experimental clients pin the generated leaf.
Run only under the current user's private EnvelopeAcceptance directory.

An optional --n3 TAG PEER after the allowed LAN peers enables a single
interruption using the current batch's private files. Alternatively,
--n3-local TAG gates dedicated loopback sockets for the local worker.
No command socket or network control API is exposed. Neither option
changes the original loopback TLS service.
"""
import asyncio
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import stat
import sys
import time
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

if __package__:
    from .acceptance_evidence import NativeVerifier, read
else:
    from acceptance_evidence import NativeVerifier, read


PORTS = (38443, 38444)
LOOPBACK = '127.0.0.1'
WORKER_PORTS = {38445: 38443, 38446: 38444}
LAB_PORTS = PORTS + tuple(range(38447, 38547))
ALL_WORKER_PORTS = {**WORKER_PORTS, **{p + 100: p for p in LAB_PORTS[2:]}}


def verified_routes(ready, trust=None):
    """Turn a signed lab configuration into an exact list of (node, TLS, HTTP) routes."""
    config = ready['config']
    if (not ready['cluster_id'].startswith('lab-') or config['cluster_id'] != ready['cluster_id']
            or (trust is not None and (any(trust[k] != ready[k] for k in
                    ('cluster_id', 'admin_public', 'bootstrap_urls'))
                    or not re.fullmatch('[0-9a-f]{64}', trust['tls_sha256'])))):
        raise ValueError('mismatched lab identity')
    native = NativeVerifier(Path(__file__).resolve().parents[1]/'target/release/envelope_ffi.dll')
    native.call(op='verify_config', config=config, admin_public=ready['admin_public'],
                now=str(time.time_ns() // 1_000_000))
    routes = []
    seen = set()
    for member in config['business_nodes']:
        node = member['node_id']
        if not re.fullmatch(r'S[1-9][0-9]{0,2}', node) or int(node[1:]) > len(LAB_PORTS):
            raise ValueError('unexpected lab member')
        port = LAB_PORTS[int(node[1:])-1]
        if member['public_url'] != f'https://{LOOPBACK}:{port}/':
            raise ValueError('non-lab public endpoint')
        raw = ready[node.lower() + '_url']
        dest = urlsplit(raw).port
        if (not dest or raw not in (f'http://{LOOPBACK}:{dest}', f'http://{LOOPBACK}:{dest}/')
                or dest in seen or dest in LAB_PORTS or dest in ALL_WORKER_PORTS):
            raise ValueError('unexpected lab upstream')
        seen.add(dest)
        routes.append((node, port, dest))
    routes.sort(key=lambda item: item[1])
    urls = [f'https://{LOOPBACK}:{port}/' for _, port, _ in routes]
    if len(set(urls)) != len(routes) or len(routes) < 2 or ready['bootstrap_urls'] != urls:
        raise ValueError('unexpected lab bootstrap')
    return routes


def _link_ports(root):
    for file in (root/'cluster/ready.json', root/'config.json', root/'lab.pem'):
        _identity(file)
    ready, trust = read(root/'cluster/ready.json'), read(root/'config.json')
    routes = verified_routes(ready, trust)
    cert = x509.load_pem_x509_certificate((root/'lab.pem').read_bytes())
    if hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest() != trust['tls_sha256']:
        raise ValueError('lab TLS pin changed')
    return tuple(port for _, port, _ in routes)


def certificate(root):
    path = root / 'lab.pem'
    if not path.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, '127.0.0.1')])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(minutes=10)).not_valid_after(now + dt.timedelta(days=2))
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
                .sign(key, hashes.SHA256()))
        with (root / 'lab.key').open('xb') as out:
            out.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        with path.open('xb') as out:
            out.write(cert.public_bytes(serialization.Encoding.PEM))
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    pin = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_alpn_protocols(['http/1.1'])
    context.load_cert_chain(path, root / 'lab.key')
    return context, pin


async def pipe(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def handle(reader, writer, port):
    upstream, tasks = None, []
    try:
        source, upstream = await asyncio.wait_for(asyncio.open_connection('127.0.0.1', port), 3)
        tasks = [asyncio.create_task(pipe(reader, upstream)), asyncio.create_task(pipe(source, writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (OSError, TimeoutError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        if upstream:
            upstream.close()


async def close_listeners(servers):
    # wait_closed also waits for accepted clients in recent Python versions.
    # Close all listening sockets first. Only the dedicated lab subprocess
    # owns these transports, and the caller has already requested shutdown.
    for server in servers:
        server.close()
    for server in servers:
        if hasattr(server, 'abort_clients'):
            server.abort_clients()
    if servers:
        await asyncio.wait_for(asyncio.gather(*(s.wait_closed() for s in servers)), 5)


class _PeerSession:
    """One tracked TCP pair, including the interval before loopback connects."""

    def __init__(self, reader, writer, port):
        self.client = writer
        self.upstream = None
        self.pumps = []
        self.closing = False
        self.job = asyncio.create_task(self.run(reader, port))

    def writers(self):
        return (self.client, self.upstream) if self.upstream is not None else (self.client,)

    def abort(self):
        for pump in self.pumps:
            pump.cancel()
        for writer in self.writers():
            writer.transport.abort()
        # Do not cancel a wait_closed future that is already being drained.
        if not self.closing:
            self.job.cancel()

    async def closed(self):
        for writer in self.writers():
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def run(self, reader, port):
        try:
            # Unlike a separate connector task, an inline timeout cannot hand
            # us a late upstream after the session has been cancelled.
            async with asyncio.timeout(3):
                source, self.upstream = await asyncio.open_connection('127.0.0.1', port)
            self.pumps = [asyncio.create_task(pipe(reader, self.upstream)),
                          asyncio.create_task(pipe(source, self.client))]
            await asyncio.wait(self.pumps, return_when=asyncio.FIRST_COMPLETED)
        except OSError:
            pass
        finally:
            self.closing = True
            for pump in self.pumps:
                pump.cancel()
            await asyncio.gather(*self.pumps, return_exceptions=True)
            for writer in self.writers():
                writer.close()
            await self.closed()

    async def stopped(self):
        await asyncio.gather(self.job, return_exceptions=True)
        # Cancellation before the task's first step skips its finally block.
        await self.closed()


def _identity(path, *, directory=False):
    info = path.lstat()
    if (not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and info.st_nlink != 1)
            or path.resolve(strict=True) != path):
        raise ValueError('unexpected lab path')
    return info.st_dev, info.st_ino


class N3Gate:
    """One cut and one explicit resume, controlled only by private batch files."""

    def __init__(self, root, host, peers, tag, peer, *, local_worker=False, ports=PORTS):
        if __package__:
            from . import acceptance_live as live
        else:
            import acceptance_live as live
        if root.name == 'live90':
            # Windows-only fixture. No phone routes and no remote cut target.
            valid = local_worker and set(peers) == {live.VM_HOST, '192.168.21.32'}
        else:
            valid = root.name in live.LAB_PACKAGES and set(peers) <= live.PHONE_IPS | {live.VM_HOST}
        if (host != live.HOST or not peers or not valid
                or len(set(ports)) < 2 or len(set(ports)) != len(ports) or not set(ports) <= set(LAB_PORTS)
                or (peer != LOOPBACK if local_worker else peer not in peers)
                or not re.fullmatch('[A-Z0-9]{2,16}', tag)
                or root != live.BASE/root.name):
            raise ValueError('unexpected N3 lab or target')
        self.root, self.batch = root, root/('batch-' + tag)
        self.peer = peer
        self.peers = frozenset({LOOPBACK} if local_worker else peers)
        self.locations = self._locations()
        if any(path.name.lower().startswith('n3-') for path in self.batch.iterdir()):
            raise ValueError('N3 batch already used')
        self.session_id = secrets.token_hex(16)
        self.phase, self.blocked, self.failed = None, False, False
        self.sessions = set()
        self.counts = dict.fromkeys(ports, 0)
        self.worker_ports = {p: dest for p, dest in ALL_WORKER_PORTS.items() if dest in self.counts}
        self.aborted = 0
        self.received = {}
        self.log = self.batch/'n3-rejects.jsonl'
        # This exclusive claim survives an unclean exit. Never reopen a
        # partially consumed N3 batch, even if the relay died before ready.
        self.log.touch(exist_ok=False)
        self.log_id = _identity(self.log)

    def _locations(self):
        return (_identity(self.root, directory=True), _identity(self.batch, directory=True),
                _identity(self.batch/'plan.json'))

    def _verify(self):
        if self.failed or self.locations != self._locations() or _identity(self.log) != self.log_id:
            raise RuntimeError('N3 control unavailable')

    def _snapshot(self, action):
        return dict(session_id=self.session_id, action=action,
                    mono_ms=time.monotonic_ns() // 1_000_000, wall_ms=time.time_ns() // 1_000_000,
                    aborted=self.aborted, rejected=sum(self.counts.values()),
                    **({} if tuple(self.counts) == PORTS else {'ports': sorted(self.counts)}),
                    **{f'rejected_{p}': count for p, count in self.counts.items()})

    def _publish(self, data):
        # Never let a partially written response be mistaken for an ACK.
        name = data['action']
        path = self.batch/('n3-' + name + ('.json' if name == 'ready' else '-ack.json'))
        tmp = self.batch/('n3-' + name + '.tmp')
        with tmp.open('xb') as out:
            out.write(json.dumps(data).encode('ascii'))
            out.flush()
            os.fsync(out.fileno())
        if os.name == 'nt':
            tmp.rename(path)  # Windows rename refuses replacement.
        else:
            os.link(tmp, path)
            tmp.unlink()
        self.phase = name

    def ready(self):
        self._verify()
        if self.phase is not None:
            raise RuntimeError('duplicate N3 startup')
        self._publish(self._snapshot('ready'))

    def _requested(self, action):
        path = self.batch/('n3-' + action + '.json')
        try:
            identity = _identity(path)
        except FileNotFoundError:
            if action in self.received:
                raise RuntimeError('removed N3 command')
            return False
        if action in self.received and self.received[action] != identity:
            raise RuntimeError('replaced N3 command')
        with path.open('rb') as src:
            info = os.fstat(src.fileno())
            if (info.st_dev, info.st_ino) != identity or info.st_size > 512:
                raise ValueError('invalid N3 command')
            # Retain raw member pairs so duplicate keys cannot mask a replay.
            pairs = json.loads(src.read(513), object_pairs_hook=tuple)
        if (not isinstance(pairs, tuple) or len(pairs) != 2
                or dict(pairs) != {'action': action, 'session_id': self.session_id}):
            raise ValueError('wrong N3 command')
        self.received[action] = identity
        return True

    def _reject(self, writer, port):
        writer.transport.abort()
        self.counts[port] += 1
        try:
            self._verify()
            data = dict(self._snapshot('reject'), port=port)
            # Append directly without creating any missing file. Closing each
            # record preserves observed attempts even on an interrupted run.
            with self.log.open('r+b') as out:
                info = os.fstat(out.fileno())
                if (info.st_dev, info.st_ino) != self.log_id:
                    raise RuntimeError('N3 rejection log changed')
                out.seek(0, os.SEEK_END)
                out.write(json.dumps(data).encode('ascii') + b'\n')
        except Exception:
            self.failed = True
            raise

    def listener(self, port):
        if port not in self.counts:
            raise ValueError('unexpected relay destination')
        # Synchronous registration prevents a pre-cut accept callback from
        # first starting its forwarding task after the cut was acknowledged.
        def accept(reader, writer):
            peer = writer.get_extra_info('peername')
            if not peer or peer[0] not in self.peers:
                writer.close()
                return
            if peer[0] != self.peer:
                return handle(reader, writer, port)
            if self.blocked or self.failed:
                self._reject(writer, port)
                return
            session = _PeerSession(reader, writer, port)
            self.sessions.add(session)

            def done(job):
                self.sessions.discard(session)
                if not job.cancelled() and job.exception() is not None:
                    self.failed = True

            session.job.add_done_callback(done)
        return accept

    async def block(self):
        self.blocked = True
        sessions = [s for s in self.sessions if not s.job.done()]
        for session in sessions:
            session.abort()
        self.aborted += len(sessions)
        if sessions:
            await asyncio.wait_for(asyncio.gather(*(s.stopped() for s in sessions)), 5)

    async def poll(self):
        self._verify()
        cut = self._requested('cut')
        resume = self._requested('resume')
        if self.phase == 'ready' and resume:
            raise RuntimeError('N3 resume before cut ACK')
        if self.phase == 'ready' and cut:
            await self.block()
            self._verify()
            if self._requested('resume'):
                raise RuntimeError('N3 resume before cut ACK')
            stamp = self._snapshot('cut')
            self.cut_ns = time.monotonic_ns()
            self._publish(stamp)
        elif self.phase == 'cut' and resume:
            if time.monotonic_ns() - self.cut_ns < 1_800_000_000_000:
                raise RuntimeError('N3 resume too early')
            # No await between sampling, opening and publishing. A failed ACK
            # closes the gate again before any new stream can be forwarded.
            stamp = self._snapshot('resume')
            self.blocked = False
            try:
                self._publish(stamp)
            except BaseException:
                self.blocked = True
                raise


async def _worker_listener(gate, bind_port):
    # Fixed 1:1 map. A collision must abort the batch, never take over an
    # existing service or silently route the worker directly to the replicas.
    if bind_port not in gate.worker_ports or gate.peer != LOOPBACK or gate.peers != {LOOPBACK}:
        raise ValueError('unexpected worker relay')
    listener = gate.listener(gate.worker_ports[bind_port])
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == 'nt':
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((LOOPBACK, bind_port))
        return await asyncio.start_server(listener, sock=sock, start_serving=False)
    except BaseException:
        sock.close()
        raise


async def local_link(root, host, peers, n3=None, *, n3_local=None):
    # The dedicated lab listener only relays encrypted TLS to its loopback
    # counterpart. Never bind all interfaces. No SSH or OS policy changes.
    if __package__:
        from . import acceptance_live as live
    else:
        import acceptance_live as live
    valid = (set(peers) == {live.VM_HOST, '192.168.21.32'} if root.name == 'live90'
             else root.name in live.LAB_PACKAGES and set(peers) <= live.PHONE_IPS | {live.VM_HOST})
    if (root != live.BASE/root.name or host != live.HOST or not peers or not valid
            or not ipaddress.ip_address(host).is_private
            or any(not ipaddress.ip_address(peer).is_private for peer in peers)):
        raise ValueError('invalid lab peers')
    ports = _link_ports(root)
    if n3_local is not None:
        if n3 is not None:
            raise ValueError('select only one N3 target')
        gate = N3Gate(root, host, peers, n3_local, LOOPBACK, local_worker=True, ports=ports)
    else:
        gate = N3Gate(root, host, peers, *n3, ports=ports) if n3 is not None else None
    servers = []
    try:
        if n3_local is not None:
            for bind_port in gate.worker_ports:
                servers.append(await _worker_listener(gate, bind_port))
        for port in ports:
            async def accept(reader, writer, port=port):
                peer = writer.get_extra_info('peername')
                if not peer or peer[0] not in peers:
                    writer.close()
                    return
                await handle(reader, writer, port)
            listener = gate.listener(port) if n3 is not None else accept
            servers.append(await asyncio.start_server(listener, host, port))
        if n3_local is not None:
            for server in servers[:len(gate.worker_ports)]:
                await server.start_serving()
        if gate:
            gate.ready()
        print('ready', flush=True)
        for _ in range(43200):
            if (root/'stop').exists() or (root/'cluster/stop').exists() or (root/('stop-'+host)).exists():
                break
            if gate:
                for _ in range(10):
                    await gate.poll()
                    await asyncio.sleep(.1)
            else:
                await asyncio.sleep(1)
    finally:
        try:
            if gate:
                await gate.block()
        finally:
            await close_listeners(servers)


async def serve(root):
    if __package__:
        from . import acceptance_live as live
    else:
        import acceptance_live as live
    if (root.parent != live.BASE or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,63}', root.name)
            or root.resolve(strict=True) != root):
        raise ValueError('unexpected lab directory')
    for file in (root/'lab.pem', root/'lab.key', root/'config.json'):
        if os.path.lexists(file):
            _identity(file)
    context, pin = certificate(root)
    ready = root / 'cluster/ready.json'
    for _ in range(1800):
        if ready.is_file():
            break
        if (root / 'stop').exists():
            return
        await asyncio.sleep(0.5)
    if any((root/name).exists() for name in ('stop', 'cluster/stop', 'cluster/stopped.json')):
        return
    _identity(ready)
    config = read(ready)
    trust_file = root / 'config.json'
    previous = read(trust_file) if trust_file.exists() else None
    if previous is not None and previous['tls_sha256'] != pin:
        raise ValueError('lab TLS pin changed')
    routes = verified_routes(config, previous)
    servers = []
    try:
        for _, port, upstream in routes:
            async def client(r, w, dest=upstream):
                await handle(r, w, dest)
            servers.append(await asyncio.start_server(client, '127.0.0.1', port, ssl=context))
        if previous is None:
            trust = {k: config[k] for k in ('cluster_id', 'admin_public', 'bootstrap_urls')}
            with trust_file.open('x', encoding='ascii') as file:
                json.dump(dict(trust, tls_sha256=pin), file)
        print('ready', flush=True)
        for _ in range(86400):
            if (root / 'stop').exists() or (root / 'cluster/stop').exists():
                break
            await asyncio.sleep(1)
    finally:
        await close_listeners(servers)


def relay_main(args):
    if '--n3-local' in args:
        if (len(args) < 5 or args[-2] != '--n3-local' or args.count('--n3-local') != 1
                or '--n3' in args):
            raise ValueError('use --n3-local TAG after the allowed LAN peers')
        return local_link(Path(args[0]), args[1], set(args[2:-2]), n3_local=args[-1])
    options = None
    if '--n3' in args:
        if len(args) < 6 or args[-3] != '--n3' or args.count('--n3') != 1:
            raise ValueError('use --n3 TAG PEER after the allowed LAN peers')
        options = tuple(args[-2:])
        args = args[:-3]
    root = Path(args[0])
    if options is None:
        root = root.resolve(strict=True)
    if len(args) == 1:
        return serve(root)
    return local_link(root, args[1], set(args[2:]), n3=options)


if __name__ == '__main__':
    asyncio.run(relay_main(sys.argv[1:]))
