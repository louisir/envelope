"""Offline only. No ADB, SSH, device locks or accepted evidence required."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_batch as batch
import acceptance_carriers as carriers
import acceptance_cleanup as clean


class Cleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.work = self.base/'Temp/Envelope-D5-abc'
        self.work.mkdir(parents=True)
        self.out = self.base/'evidence/test'
        self.out.parent.mkdir()
        self.folder = self.work/('batch-'+'a'*32)
        for ctx in (patch.dict(os.environ, LOCALAPPDATA=str(self.base)),
                    patch.object(clean, 'OUTPUT', self.out.parent),
                    patch.object(clean, 'exclusive', return_value=nullcontext())):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.runner = batch.controller('groups/groups.py')

    def fixture(self, real=False):
        self.out.mkdir()
        self.folder.mkdir()
        source = self.work/'win/worker'
        source.mkdir(parents=True)
        table = {}
        for name in clean.WORKER:
            for root in (source, self.folder):
                (root/name).write_bytes(name.encode())
            table[name] = clean.sha(source/name)
        self.table = table
        self.candidate = dict(probe=False, vm=123 if real else None, frozen=dict(files=table, apk='e'*64))
        clean.write_new(self.out/'candidate.json', self.candidate)
        clean.write_new(self.out/'retired.json', dict(vm=real, phones=list(carriers.PHONES) if real else []))
        for name in ('audit', 'host-inventory'):
            clean.write_new(self.out/(name+'.json'), dict(verified=True, ids=['msg'], result_guards_verified=1))
        if real:
            clean.write_new(self.out.parent/'freeze.json', self.candidate['frozen'])
            clean.write_new(self.out/'vm-hashes.json', table)
        self.relay = self.out/'private/ha-runtime-test/1234'
        self.wals = []
        for i in range(3):
            wal = self.relay/f'etcd-{i}/data/member/wal'
            wal.mkdir(parents=True)
            for name in ('0.tmp', '0000000000000000-0000000000000000.wal'):
                path = wal/name
                path.write_bytes(bytes(65536))
                self.wals.append(path)
        (self.relay/'S1.sqlite3').write_bytes(b'protected')

    def invoke(self, args, code=0):
        def child(command, **kw):
            self.assertEqual(command[2], str(self.runner))
            self.fixture()
            return subprocess.CompletedProcess(command, code)
        with patch.object(subprocess, 'run', side_effect=child):
            return batch.launch(self.runner, self.work, self.out, args)

    def test_automatic_after_zero_exit(self):
        with patch.object(clean, 'compress_file', return_value=123) as compact, \
             patch('psutil.process_iter', return_value=[]):
            self.assertEqual(self.invoke(['--host']), 0)
        self.assertEqual(compact.call_count, 6)
        self.assertEqual(clean.read(self.out/'cleanup.json')['actions']['relay']['reclaimed_bytes'], 738)
        self.assertEqual((self.relay/'S1.sqlite3').read_bytes(), b'protected')
        self.assertFalse(any(self.folder.iterdir()))
        self.assertEqual(len(list((self.work/'win/worker').iterdir())), 8)

    def test_failure_with_retired_marker_is_untouched(self):
        with patch.object(batch, 'finish') as finish:
            self.assertEqual(self.invoke(['--host'], 9), 9)
            finish.assert_not_called()
        self.assertTrue((self.folder/clean.WORKER[0]).exists())

    def test_probe_is_untouched(self):
        with patch.object(batch, 'finish') as finish:
            self.assertEqual(self.invoke(['--probe', '--host']), 0)
            finish.assert_not_called()

    def test_contended_lock_is_not_retried(self):
        with patch.object(clean, 'exclusive', side_effect=clean.Skip('execution_busy')) as lock:
            self.assertEqual(self.invoke(['--host']), 0)
            lock.assert_called_once()
        self.assertEqual(clean.read(self.out/'cleanup.json')['reason'], 'execution_busy')
        self.assertEqual(len(list(self.folder.iterdir())), 8)

    def test_missing_or_mismatched_audit(self):
        self.fixture()
        (self.out/'audit.json').write_text('{}')
        with self.assertRaises((KeyError, clean.Skip)):
            batch.finish(self.work, self.out, set(), None, False, None)
        self.assertEqual(len(list(self.folder.iterdir())), 8)

    def test_reject_unknown_controller_and_old_work(self):
        with self.assertRaises(clean.Skip):
            batch.controller('../confirmed_streams.py')
        self.fixture()
        with self.assertRaises(clean.Skip):
            batch.capture(self.work, self.out)
        with self.assertRaises(clean.Skip):
            batch.new_folder(self.work, {self.folder.name})
        (self.work/('batch-'+'b'*32)).mkdir()
        with self.assertRaises(clean.Skip):
            batch.new_folder(self.work, set())

    def test_unknown_or_changed_worker_keeps_entire_copy(self):
        self.fixture()
        other = self.folder/'extra'
        other.touch()
        with self.assertRaises(clean.Skip):
            clean.worker_copy(self.folder, self.table)
        other.unlink()
        (self.folder/clean.WORKER[-1]).write_bytes(b'changed')
        with self.assertRaises(clean.Skip):
            clean.worker_copy(self.folder, self.table)
        self.assertEqual(len(list(self.folder.iterdir())), 8)

    def test_hardlink_rejected(self):
        self.fixture()
        (self.base/'other').hardlink_to(self.folder/clean.WORKER[0])
        with self.assertRaises(clean.Skip):
            clean.worker_copy(self.folder, self.table)

    def test_unknown_log_skips_whole_relay(self):
        self.fixture()
        (self.wals[-1].parent/'other.wal').touch()
        with patch.object(clean, 'compress_file') as compact, self.assertRaises(clean.Skip):
            clean.compress_relay(self.relay)
        compact.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'NTFS')
    def test_ntfs_content_and_idempotence(self):
        self.fixture()
        before = [clean.sha(p) for p in self.wals]
        result = clean.compress_relay(self.relay)
        self.assertEqual(result['files'], 6, result)
        self.assertGreater(result['reclaimed_bytes'], 0)
        self.assertEqual([clean.sha(p) for p in self.wals], before)
        self.assertEqual(clean.compress_relay(self.relay)['files'], 0)

    def test_vm_identity_and_no_recursive_delete(self):
        self.fixture(True)
        live = Mock()
        vm = live.VM.return_value
        vm.ps.return_value = f'verified {sum(map(len, self.table))}'
        space = Mock()
        space.vm_reading.return_value = {'free_bytes': 42}
        result = clean.vm_copies(live, space, {}, 123, self.out, self.work, self.candidate)
        self.assertEqual(result['files'], 8)
        live.VM.assert_called_once_with({}, 'live123')
        live.require_idle_windows.assert_called_once_with(self.out, vm)
        cmd = vm.ps.call_args.args[0]
        self.assertIn('EnvelopeAcceptance\\live123', cmd)
        self.assertNotIn('-Recurse', cmd)
        for name, digest in self.table.items():
            self.assertIn(f"'{name}'='{digest}'", cmd)
        vm.close.assert_called_once()

    def test_changed_vm_manifest_prevents_connection(self):
        self.fixture(True)
        (self.out/'vm-hashes.json').write_text('{}')
        live = Mock()
        with self.assertRaises(clean.Skip):
            clean.vm_copies(live, Mock(), {}, 123, self.out, self.work, self.candidate)
        live.VM.assert_not_called()

    def test_mobile_queue_mismatch_no_device_call(self):
        live = Mock(APP=carriers.APP, assert_slot=Mock())
        with patch.object(carriers, 'ticket', return_value=90), self.assertRaises(clean.Skip):
            carriers.phone_copy(live, Mock(), {}, 'U-A', {}, self.out, 'b'*64, 89)
        self.assertEqual(live.mock_calls, [])

    def test_busy_device_no_removal(self):
        self.fixture(True)
        live = Mock(APP=carriers.APP, assert_slot=Mock())
        live.adb.side_effect = [b'package:/data/app/com.iamlouis.envelope.fil05/base.apk',
                                b'b'*64, b'disk', b'', b'NAME\ncom.iamlouis.envelope.fil05:worker']
        with patch.object(carriers, 'ticket', return_value=1), \
             patch.object(carriers, 'checked'), patch.object(carriers, 'sessions'), \
             patch.object(carriers, 'phone_command'), self.assertRaises(clean.Skip):
            carriers.phone_copy(live, Mock(), {}, 'U-A', dict(retained='', digest='', length=0),
                                self.out, 'b'*64, 1)
        live.private.assert_not_called()

    def test_both_mobile_roles_and_exact_files(self):
        self.fixture(True)
        for role, leaf in zip(carriers.PHONES, ['sample-64.bin', 'incoming-64.envelope']):
            live = Mock(APP=carriers.APP, assert_slot=Mock())
            live.adb.side_effect = [b'package:/data/app/com.iamlouis.envelope.fil05/base.apk',
                                    b'b'*64, b'disk', b'', b'NAME\ninit', b'disk']
            live.private.return_value = b'verified\n'
            space = Mock()
            space.phone_reading.return_value = {'free_bytes': 42}
            route = dict(retained='', digest='f'*64, store='c'*32, leaf=leaf,
                         length=(64 if role == 'U-A' else 90)*1024**2)
            with patch.object(carriers, 'ticket', return_value=1), \
                 patch.object(carriers, 'checked'), patch.object(carriers, 'sessions', return_value=['a'*32]):
                carriers.phone_copy(live, space, {}, role, route, self.out, 'b'*64, 1)
            _, label, cmd = live.private.call_args.args
            self.assertEqual(label, role)
            self.assertEqual([s for s in cmd.splitlines() if s.startswith('rm ')], ['rm '+leaf])
            self.assertIn('sha256sum '+leaf, cmd)
            self.assertIn('test ! -e next', cmd)
            self.assertNotIn("'", cmd)
            for key in ('store', 'leaf', 'digest'):
                with self.assertRaises(clean.Skip):
                    carriers.phone_command({**route, key:'../x'}, ['a'*32])

    def test_mobile_unfinished_session(self):
        self.fixture(True)
        trace = self.out/'trace.jsonl'
        trace.write_text(json.dumps(dict(role='test', data=dict(session='a'*32, device='V-A'))))
        with self.assertRaises(clean.Skip):
            carriers.sessions(self.out, 'V-A')

    def test_four_roles_after_retirement_and_isolated_failure(self):
        self.fixture(True)
        old = batch.live.APP
        with patch.object(batch.live.lab, 'read', return_value={}), \
             patch.object(carriers, 'stream_plan', return_value={'U-A': {}, 'V-A': {}}), \
             patch.object(carriers, 'phone_copy', side_effect=[clean.Skip('phone_busy'), {}]) as phones, \
             patch.object(carriers, 'local_transport', return_value={}), \
             patch.object(clean, 'vm_copies', return_value={}), \
             patch.object(clean, 'local_copies', return_value={}), \
             patch.object(batch, 'relay', return_value={}):
            result = batch.finish(self.work, self.out, set(), 123, True, 12)['actions']
        self.assertEqual([call.args[3] for call in phones.call_args_list], ['U-A', 'V-A'])
        self.assertEqual(result['U-A']['reason'], 'phone_busy')
        self.assertTrue(all(result[r]['status'] == 'ok' for r in ('U-W','V-W','V-A','relay')))
        self.assertEqual(batch.live.APP, old)

    def test_edited_freeze_preserves_files(self):
        self.fixture(True)
        (self.out.parent/'freeze.json').write_text('{}')
        with patch.object(clean, 'vm_copies') as vm, self.assertRaises(clean.Skip):
            batch.finish(self.work, self.out, set(), 123, True, 12)
        vm.assert_not_called()
        self.assertEqual(len(list(self.folder.iterdir())), 8)

    def test_stream_plan_and_original_preservation(self):
        self.fixture(True)
        stores = {role: digit*32 for role,digit in zip(['U-W','V-W','U-A','V-A'],'1234')}
        clean.write_new(self.out/'devices.json', dict(real=True, stores=stores))
        host = self.folder/stores['U-W']
        sealed = host/'profile/Downloads/Envelope/sealed'
        sealed.mkdir(parents=True)
        incoming = host/'incoming-64.envelope'
        outgoing = host/'outgoing-64.envelope'
        original = sealed/'envelope-test.envelope'
        for path in (incoming, outgoing, original):
            path.write_bytes(b'wire')
        for sender, target in [('U-A','U-W'), ('U-W','V-A')]:
            meta = dict(id=sender, bytes=64*1024**2, wireBytes=100*1024**2,
                        wireSha='d'*64, contentSha='e'*64)
            clean.write_new(self.out/(sender+'-stream.json'),
                            dict(sender=sender, target=target, mib=64, seal=meta, opened=meta))
        with original.open('r+b') as fp:
            fp.truncate(100*1024**2)
        with patch.object(carriers, 'checked', side_effect=lambda p,*args:p):
            routes = carriers.stream_plan(self.out, self.folder)
        original.write_bytes(b'wire')
        self.assertEqual(routes['U-A']['leaf'], 'sample-64.bin')
        self.assertEqual(routes['V-A']['leaf'], 'incoming-64.envelope')
        with self.assertRaises(clean.Skip):
            carriers.local_transport(routes)
        self.assertTrue(outgoing.is_file())
        routes['V-A'].update(length=4, digest=clean.sha(original))
        carriers.local_transport(routes)
        self.assertFalse(outgoing.exists())
        self.assertTrue(original.is_file() and incoming.is_file())


if __name__ == '__main__':
    unittest.main()
