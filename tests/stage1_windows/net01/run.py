"""Isolated Windows NET-01 diagnostics. No desktop, product bootstrap or phone operations."""
import argparse
import base64
import contextlib
import datetime as dt
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlparse
import uuid

import psutil
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from scripts import acceptance_lab as lab, acceptance_live as live, acceptance_live_space as space
from scripts.acceptance_cases import check_delivery
from scripts.acceptance_evidence import sha, write_new

ENTRY = 'Envelope.Windows.Acceptance.dll'
FILES = [ENTRY, 'Envelope.Windows.Acceptance.runtimeconfig.json', 'Envelope.Windows.Acceptance.deps.json',
         'Envelope.Windows.Core.dll', 'Envelope.Windows.dll', 'QRCoder.dll', 'zxing.dll', 'envelope_ffi.dll']
CASES = ('mailbox', 'direct', 'route', 'ackloss', 'recovery')
LOOP = '127.0.0.1'


class CpuLoad(RuntimeError):
    """A complete capacity check found sustained CPU contention."""


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_frame(stream):
    size = stream.read(4)
    require(len(size) == 4 and 0 < int.from_bytes(size, 'big') <= 8*1024*1024, 'invalid frame')
    body = stream.read(int.from_bytes(size, 'big'))
    require(len(body) == int.from_bytes(size, 'big'), 'short frame')
    return size + body


def tls(folder):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'NET01 disposable')])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-dt.timedelta(minutes=2))
            .not_valid_after(now+dt.timedelta(minutes=10)).sign(key, hashes.SHA256()))
    pem = folder/'temporary.pem'
    with pem.open('xb') as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(pem))
    pem.unlink()
    return ctx, cert.fingerprint(hashes.SHA256()).hex().upper()


def pipe(src, dst):
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    with contextlib.suppress(OSError):
        dst.shutdown(socket.SHUT_WR)


class Port(socketserver.ThreadingTCPServer):
    daemon_threads = False

    def verify_request(self, sock, address):
        return address[0] == self.peer

    def handle_error(self, request, address):
        self.errors.append(type(sys.exception()).__name__)


@contextlib.contextmanager
def endpoint(host, peer, fn):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(12)
            fn(self.request)
    with Port((host, 0), Handler) as server:
        server.peer, server.errors = peer, []
        thread = threading.Thread(target=server.serve_forever, args=(.05,))
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join()
    require(not server.errors, 'unexpected peer connection error')


class Worker:
    def __init__(self, batch, vm, label, /, **cfg):
        self.batch, self.label, self.events = batch, label, []
        self.local = vm is None
        if self.local:
            self.proc = subprocess.Popen(['dotnet', str(batch.local/ENTRY)], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=live.FLAGS, cwd=batch.local)
            self.stdin, self.stdout = self.proc.stdin, self.proc.stdout
        else:
            self.stdin, self.stdout, self.stderr = vm.client.exec_command(
                'dotnet ' + vm.root + ENTRY, timeout=55)
            self.proc = self.stdout.channel
        self.send(json.dumps(cfg))

    def send(self, command):
        self.stdin.write((command+'\n').encode('ascii'))
        self.stdin.flush()

    def until(self, field):
        while line := self.stdout.readline():
            event = json.loads(line)
            self.batch.log(self.label, event)
            self.events.append(event)
            require('error' not in event, 'worker error: '+self.label)
            if field in event:
                return event
        raise RuntimeError('worker ended without '+field)

    def close(self):
        if self.local:
            self.stdin.close()
            code = self.proc.wait(timeout=20)
        else:
            self.proc.shutdown_write()
            code = self.proc.recv_exit_status()
        self.batch.log(self.label, dict(exit=code))
        require(code == 0, 'worker nonzero exit')

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if args[0]:
            with contextlib.suppress(Exception):
                self.close()
        else:
            self.close()


class Batch:
    def __init__(self, path, work, vm):
        self.out, self.local, self.vm = path, work, vm
        self.host, self.peer = (live.HOST, live.VM_HOST) if vm else (LOOP, LOOP)
        self.mutex = threading.Lock()
        self.ids = []
        self.traces = {}
        self.case = 'setup'

    def log(self, role, data):
        with self.mutex:
            with (self.out/'trace.jsonl').open('a',encoding='utf8') as f:
                f.write(json.dumps(dict(mono=time.monotonic_ns(),case=self.case,role=role,data=data))+'\n')

    def guard(self, phase):
        counts = {'temp': space.local_reading(Path(os.environ['TEMP'])),
                  'host': space.local_reading(Path(os.environ['LOCALAPPDATA'])/'Temp'),
                  'work': space.local_reading(self.out), 'client': space.local_reading(self.local)}
        if self.vm:
            counts['vm'] = space.vm_reading(self.vm)
            before = time.time_ns()//1000000
            remote = int(self.vm.ps('[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()').strip())
            after = time.time_ns()//1000000
            self.log('clock',dict(rtt=after-before,offset_min=remote-after,offset_max=remote-before))
            if phase != 'end':
                require(0<=after-before<5000 and before-30000<remote<after+30000,'unsafe clock for signed requests')
        cpu = psutil.cpu_percent(1)
        if phase != 'end':
            for _ in range(90 if phase in ('zero','deploy') else 12):
                if cpu < 85:
                    break
                self.log('guard',dict(phase='yield',cpu=cpu))
                cpu = psutil.cpu_percent(1)
        self.log('guard',dict(at=dt.datetime.now(lab.CHINA).isoformat(),phase=phase,readings=counts,cpu=cpu))
        require(all(r['margin_bytes'] > 256*1024**2 for r in counts.values()),'space')
        if phase != 'end' and not cpu < 85:
            raise CpuLoad('cpu load')
        return True

    def once(self, vm, label, mode, name, key):
        with Worker(self, vm, label, mode=mode, name=name) as job:
            return job.until(key)

    def bridge(self, sock):
        with self.ctx.wrap_socket(sock,server_side=True) as client, socket.create_connection(
                (LOOP, self.relay_port),timeout=12) as target:
            t = threading.Thread(target=pipe,args=(client,target))
            t.start()
            pipe(target,client)
            t.join(timeout=13)
            require(not t.is_alive(),'TLS pipe remained active')

    def gate(self, kind, sock):
        with sock.makefile('rb') as f:
            frame = read_frame(f)
            body = base64.urlsafe_b64encode(hashlib.sha256(frame[4:]).digest()).decode().rstrip('=')
            result = 'failed'
            if (kind == 'direct' and self.case in ('direct','ackloss')) or (
                    kind == 'route' and self.case == 'route'):
                with socket.create_connection((LOOP,self.receiver),timeout=8) as target:
                    target.sendall(frame)
                    with target.makefile('rb') as stream:
                        reply = read_frame(stream)
                    ack = json.loads(reply[4:])
                    self.log('ack',ack)
                    result = 'ack_lost' if self.case=='ackloss' else 'returned'
            event = dict(via=kind,hash=body,result=result)
            self.traces[self.case].append(event)
            self.log('wire',event)
            if result=='returned':
                sock.sendall(reply)

    def run_case(self, case):
        self.case = case
        self.traces[case] = []
        require(self.guard('begin') is True,'guard')
        a,b = uuid.uuid4().hex, uuid.uuid4().hex
        sender = self.once(self.vm,'source','init',a,'empty')
        recipient = self.once(None,'target','init',b,'empty')
        require(sender['empty'] and recipient['empty'] and sender['KeyId']!=recipient['KeyId'],'identities')
        text = 'D1-'+a
        body = digest(text.encode())
        write_new(self.out/(case+'-intent.json'),dict(source=sender['KeyId'],target=recipient['KeyId'],
            source_device=sender['DeviceId'],target_device=recipient['DeviceId'],case=case,body=body,
            scope='single',excluded='all other identities',network='private LAN' if self.vm else 'loopback'))
        with endpoint(self.host,self.peer,lambda s:self.gate('direct',s)) as direct, \
             endpoint(self.host,self.peer,lambda s:self.gate('route',s)) as route:
            cfg = dict(case=case,cluster=self.cluster,admin=self.admin,host=self.host,
                       pin=self.pin,direct=direct,route=route)
            with Worker(self,None,'target',mode='listen',name=b,contact=sender['contact'],
                        device=sender['DeviceId'],url=self.local_url,**cfg) as rx:
                ready = rx.until('listening')
                require(ready['empty'],'fresh receiver')
                self.receiver = ready['listening']
                tx_cfg = dict(name=a,contact=recipient['contact'],device=recipient['DeviceId'],
                              text=text,url=self.source_url,**cfg)
                with Worker(self,self.vm,'source',mode='send',**tx_cfg) as tx:
                    frozen = tx.until('staged')
                    binding = frozen['staged']
                    eid = binding['EnvelopeId']
                    require(binding['RecipientKeyId']==recipient['KeyId'] and binding['SenderKeyId']==sender['KeyId']
                            and frozen['logical']==eid and frozen['body']==body,'frozen identity')
                    sent = tx.until('end')['end']
                    require(sent['binding']==binding,'changed after send')
                    if case=='recovery':
                        require(sent['pending']=='Pending' and sent['retained'] and not sent['verified']
                                and any('blocked' in e for e in tx.events),'unconfirmed outage')
                        tx.send('stop')
                    else:
                        self.finish(tx,rx,binding,sent)
                if case=='recovery':
                    with Worker(self,self.vm,'source',mode='resume',original=eid,**tx_cfg) as again:
                        before = again.until('reopened')['reopened']
                        require(before==sent,'reopen changed original')
                        self.finish(again,rx,binding,again.until('end')['end'])
                rx.send('stop')
                original = rx.until('end')['end']
        src = self.once(self.vm,'source-reopen','check',a,'count')
        dst = self.once(None,'target-reopen','check',b,'count')
        require(original==dst and src['binding']==binding and src['verified'] and src['delivery']=='Delivered'
                and src['result'] and json.loads(src['result'])==json.loads(dst['ack'])
                and dst['ackId']==eid and dst['ackHash']==binding['EnvelopeSha256'] and dst['outcome']=='Delivered'
                and dst['count']==src['count']==1 and src['id']==dst['id']==eid and src['body']==dst['body']==body
                and src['direction']=='Outgoing' and dst['direction']=='Incoming' and not dst['hidden']
                and src['self']==dst['peer']==sender['KeyId'] and dst['self']==src['peer']==recipient['KeyId'],
                'reopened delivery mismatch')
        render = self.once(None,'target-render','render',b,'offscreen')
        require(render['offscreen']==render['total']==1 and render['body']==body and render['id']==eid,'offscreen')
        wire = self.traces[case]
        require([r['via'] for r in wire]==(['direct'] if case=='direct' else ['direct','route'])
                and all(r['hash']==binding['EnvelopeSha256'] for r in wire),'wrong wire')
        if case!='direct':
            require(any(e.get('http','').startswith('/v2/routes/') and e['status']==200
                        for e in tx.events),'missing discovery')
        attempts = [dict(envelope_id=eid,via=r['via'],result='confirmed' if r['result']=='returned' else r['result'])
                    for r in wire]
        if case=='recovery':
            attempts.append(dict(envelope_id=eid,via='mailbox',result='failed'))
        if eid in self.ids:
            attempts.append(dict(envelope_id=eid,via='mailbox',result='confirmed'))
        source,target = ('V-W','U-W') if self.vm else ('loop1','loop2')
        proof = dict(sent=[dict(source=source,platform='W',logical_id=eid,body_sha256=body,
                     targets=[dict(device=target,platform='W',role='peer',envelope_id=eid)])],
            received=[dict(logical_id=eid,device=target,envelope_id=eid,body_sha256=body,verified=True,reopened=True,
                ack_verified=src['verified'],stored=dst['count'],displayed=render['offscreen'],false_success=False,
                attempts=attempts,pending_after_restart=case=='recovery')],
            real_devices=bool(self.vm),surface='wpf_offscreen',formal_case_passed=False)
        check_delivery('NET-01_W-W_single_'+case, proof)
        write_new(self.out/(case+'-delivery.json'),proof)
        print('checked',case,flush=True)

    def finish(self, tx, rx, binding, state):
        require(state['binding']==binding,'changed binding')
        if self.case in ('direct','route'):
            require(state['verified'] and state['storage']=='LocalPending' and
                    not any(e.get('http')=='/v2/envelopes' for e in tx.events),'direct signature')
            tx.send('stop')
            return
        require(state['storage']=='Replicated' and not state['verified'] and not state['result']
                and state['retained'] and any(e.get('http')=='/v2/envelopes' and e['status']==200 for e in tx.events),
                'replicated but not yet signed')
        self.ids.append(binding['EnvelopeId'])
        rx.send('pull')
        pulled = rx.until('after')
        require(pulled['after']['ackId']==binding['EnvelopeId'] and pulled['after']['count']==1,'target pull')
        tx.send('poll')
        require(tx.until('final')['final']['verified'],'status proof')


def serve(batch, binary, etcd, folder, cases):
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith('ETCD_') and not k.upper().endswith('PROXY')}
    env.pop('ENVELOPE_NET01_ACCOUNTS', None)
    env.pop('ENVELOPE_NET01_CONCURRENT', None)
    if getattr(batch,'accounts',False):
        env['ENVELOPE_NET01_ACCOUNTS']='two'
        if getattr(batch,'concurrent_receipts',False):
            require(len(cases)==1,'one concurrent batch per relay')
            env['ENVELOPE_NET01_CONCURRENT']='2' if cases[0] in ('direct','route') else '3'
        batch.members=folder
    db = batch.out/'private'
    db.mkdir()
    env.update(ENVELOPE_TCP_INTEROP=str(folder), ETCD_BIN=str(etcd), NO_PROXY='*', CARGO_TARGET_DIR=str(db))
    cmd = [str(binary),'tcp_interop::host','--exact','--ignored','--nocapture','--test-threads=1']
    with subprocess.Popen(cmd, cwd=folder, env=env, stdin=subprocess.DEVNULL, creationflags=live.FLAGS,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        try:
            start = time.monotonic()
            while not (folder/'relay.json').is_file():
                require(proc.poll() is None and time.monotonic()-start<40,'relay start')
                time.sleep(.1)
            info = lab.read(folder/'relay.json')
            batch.cluster = info['config']['cluster_id']
            batch.admin = info['admin_public']
            batch.local_url = info['s1_url']
            parsed = urlparse(batch.local_url)
            require(parsed.hostname==LOOP and parsed.scheme=='http' and parsed.port>1024 and
                    batch.cluster.startswith('lab-tcp-'),'private endpoint')
            batch.relay_port = parsed.port
            write_new(batch.out/'relay.json',info)
            batch.ctx,batch.pin = tls(folder)
            with (endpoint(batch.host,batch.peer,batch.bridge) if batch.vm else contextlib.nullcontext()) as port:
                batch.source_url = 'https://'+batch.host+':'+str(port)+'/' if port else batch.local_url
                if batch.vm:
                    # No business request until both outbound LAN reachability and worker identity are confirmed.
                    with endpoint(batch.host,batch.peer,lambda s:s.sendall(b'Z')) as probe:
                        result = batch.vm.ps(f"""
$client=New-Object Net.Sockets.TcpClient
try {{ $client.ConnectAsync('{live.HOST}',{probe}).Wait(3500) | Out-Null
  $client.ReceiveTimeout=3500
  if (!$client.Connected -or $client.GetStream().ReadByte() -ne 90) {{throw 'not connected'}}
  'connected'
}} finally {{ $client.Close() }}
""").strip()
                    require(result=='connected','lab LAN')
                    batch.log('preflight',dict(vm_tcp=True))
                for case in cases:
                    require(time.monotonic()-start < (94 if case=='recovery' else 125),'close budget')
                    batch.run_case(case)
        finally:
            if proc.poll() is None:
                inventory=dict(ids=batch.ids)
                if hasattr(batch,'direct_bindings'):
                    inventory['direct']=list(batch.direct_bindings.values())
                write_new(folder/'stop.tmp',inventory)
                (folder/'stop.tmp').rename(folder/'stop.json')
            output = proc.communicate(timeout=170)[0].decode('utf8','replace')
            (batch.out/'relay.log').write_text(output.replace(str(folder),'[tmp]'),encoding='utf8')
            batch.log('host',dict(exit=proc.returncode))
            if (folder/'relay-done.json').is_file():
                write_new(batch.out/'host-inventory.json',lab.read(folder/'relay-done.json'))
    require(proc.returncode==0 and '1 passed; 0 failed;' in output,'host inventory')
    audit = lab.read(folder/'relay-done.json')
    direct=set(getattr(batch,'direct_bindings',{}))
    require(audit['verified'] and audit['ids']==batch.ids and set(audit.get('direct_ids',[]))==direct
            and audit['result_guards_verified']==len(batch.ids)+len(direct),'audit')
    write_new(batch.out/'audit.json',audit)


def deploy(batch, files):
    vm=batch.vm
    live.require_idle_windows(batch.out,vm)
    require(vm.ps('Test-Path -LiteralPath $root').strip()=='False','old VM directory')
    require(batch.guard('deploy') is True,'deploy')
    require(vm.ps("""
$p=Split-Path -Parent $root
if ((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'unexpected path'}
if ((Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average -ge 80){throw 'busy'}
[void](New-Item -ItemType Directory -Path $root -ErrorAction Stop)
'fresh'
""").strip()=='fresh','vm prepare')
    for name in FILES:
        with vm.sftp.open(vm.root+name,'wx') as stream:
            stream.write((batch.local/name).read_bytes())
        require(digest(vm.get(name))==files[name],'remote hash')
    require(sorted(vm.sftp.listdir(vm.root))==sorted(FILES),'inventory')
    write_new(batch.out/'vm-hashes.json',files)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('build',type=Path)
    ap.add_argument('out',type=Path)
    ap.add_argument('--vm-run',type=int)
    ap.add_argument('--cases',choices=CASES,nargs='+',default=CASES)
    args=ap.parse_args()
    require(len(set(args.cases))==len(args.cases),'duplicate case')
    out=args.out.resolve()
    require(out.is_relative_to(ROOT/'artifacts/acceptance') and not out.exists(),'new evidence')
    build=args.build.resolve(strict=True)
    worker=build/'worker'
    binary, = (build/'rust/debug/deps').glob('ha_runtime-*.exe')
    etcd=ROOT/'target/tools/etcd-v3.6.14-windows-amd64/etcd.exe'
    files={name:sha(worker/name) for name in FILES}
    require(files['envelope_ffi.dll']==sha(build/'rust/release/envelope_ffi.dll'),'wrong FFI')
    require(space.local_reading(ROOT)['margin_bytes']>512*1024**2 and
            space.local_reading(Path(os.environ['TEMP']))['margin_bytes']>512*1024**2,'capacity')
    out.mkdir()
    write_new(out/'candidate.json',dict(at=dt.datetime.now(lab.CHINA).isoformat(),cases=args.cases,
        vm_run=args.vm_run,worker=files,relay=sha(binary),etcd=sha(etcd),script=sha(Path(__file__)),
        source=sha(Path(__file__).with_name('Program.cs'))))
    with contextlib.ExitStack() as cleanup:
        lock = cleanup.enter_context((Path.home()/'AppData/Local/EnvelopeAcceptance/execution.lock').open('rb'))
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        work=build/('work-'+uuid.uuid4().hex)
        work.mkdir()
        for name in FILES:
            shutil.copyfile(worker/name,work/name)
            require(sha(work/name)==files[name],'local hash')
        vm=None
        if args.vm_run:
            vm=live.VM(lab.read(lab.PROFILE),'live'+str(args.vm_run))
            cleanup.callback(vm.close)
        batch=Batch(out,work,vm)
        try:
            if vm:
                deploy(batch,files)
            require(batch.guard('zero') is True,'zero')
            folder=Path(tempfile.mkdtemp(prefix='read-interop-',dir=Path(os.environ['LOCALAPPDATA'])/'Temp'))
            serve(batch,binary,etcd,folder,args.cases)
        finally:
            if vm:
                require(vm.ps(r"""
$found=@(Get-CimInstance Win32_Process -Filter "Name='dotnet.exe'" | Where-Object {
    $_.CommandLine -like ('*'+(Split-Path -Leaf $root)+'*Envelope.Windows.Acceptance.dll*') })
$found.Count
""").strip()=='0','VM worker not retired')
                live.require_idle_windows(out,vm)
            batch.guard('end')
            write_new(out/'retired.json',dict(at=dt.datetime.now(lab.CHINA).isoformat(),vm_checked=bool(vm),
                       pending_commands=0 if (out/'audit.json').exists() else None))
    print('audit and shutdown checked')


if __name__=='__main__':
    main()
