"""N3 relay gate tests. No sockets, lab process, real profile or device."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from scripts import acceptance_live as live
from scripts import acceptance_tls as tls


class FakeWriter:
    def __init__(self, addr, hold=False):
        self.addr = addr
        self.transport = Mock()
        self.closed = asyncio.Event()
        self.waiting = asyncio.Event()
        self.close = Mock()
        if not hold:
            self.closed.set()

    def get_extra_info(self, name):
        assert name == 'peername'
        return (self.addr, 8000)

    async def wait_closed(self):
        self.waiting.set()
        await self.closed.wait()


class N3Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.root = self.base/'live06'
        self.tag = 'N3AA'
        self.batch = self.root/('batch-' + self.tag)
        self.batch.mkdir(parents=True)
        (self.batch/'plan.json').write_text('{}')
        self.peers = set(live.PHONE_IPS) | {live.VM_HOST}
        self.peer, self.other = sorted(live.PHONE_IPS)
        stack.enter_context(patch.object(live, 'BASE', self.base))
        # These socket-free gate tests use a synthetic directory. Signed
        # fixture loading and dynamic route selection have separate tests.
        stack.enter_context(patch.object(tls, '_link_ports', return_value=tls.PORTS))
        self.connect = stack.enter_context(patch.object(tls.asyncio, 'open_connection', new_callable=AsyncMock))
        self.socket = stack.enter_context(patch.object(tls, 'socket'))
        self.listen = stack.enter_context(patch.object(tls.asyncio, 'start_server', new_callable=AsyncMock))
        self.clock = stack.enter_context(patch.object(tls, 'time'))
        self.clock.time_ns.return_value = 1_900_000_000_000_000_000
        self.clock.monotonic_ns.return_value = 123_000_000_999

    def gate(self):
        return tls.N3Gate(self.root, live.HOST, self.peers, self.tag, self.peer)

    def data(self, name):
        return json.loads((self.batch/('n3-' + name + '.json')).read_bytes())

    def begin(self):
        gate = self.gate()
        gate.ready()
        ready = self.data('ready')
        self.assertEqual(ready, dict(session_id=gate.session_id, action='ready', mono_ms=123000,
                                     wall_ms=1900000000000, aborted=0, rejected=0,
                                     rejected_38443=0, rejected_38444=0))
        self.assertRegex(gate.session_id, r'^[0-9a-f]{32}$')
        return gate

    def command(self, gate, action):
        path = self.batch/f'n3-{action}.json'
        with path.open('x') as out:
            json.dump(dict(session_id=gate.session_id, action=action), out)
        return path

    async def test_cut_drains_both_ports_before_ack_and_rejects_until_resume(self):
        gate = self.begin()
        clients = [FakeWriter(self.peer, hold=True) for _ in tls.PORTS]
        servers = [FakeWriter('127.0.0.1', hold=True) for _ in tls.PORTS]
        self.connect.side_effect = [(asyncio.StreamReader(), server) for server in servers]
        for port, writer in zip(tls.PORTS, clients):
            gate.listener(port)(asyncio.StreamReader(), writer)
        await asyncio.sleep(0)
        self.assertEqual(self.connect.await_count, 2)
        self.command(gate, 'cut')
        cutting = asyncio.create_task(gate.poll())
        await asyncio.wait_for(clients[0].waiting.wait(), 1)
        self.assertTrue(gate.blocked)
        for writer in clients + servers:
            writer.transport.abort.assert_called_once()
        for writer in clients:
            writer.closed.set()
        await asyncio.wait_for(servers[0].waiting.wait(), 1)
        self.assertFalse((self.batch/'n3-cut-ack.json').exists())
        for writer in servers:
            writer.closed.set()
        self.clock.monotonic_ns.return_value += 888_000_000
        await asyncio.wait_for(cutting, 1)
        cut = self.data('cut-ack')
        self.assertEqual((cut['action'], cut['aborted'], cut['mono_ms']), ('cut', 2, 123888))
        for port in (38443, 38444, 38444):
            denied = FakeWriter(self.peer)
            self.assertIsNone(gate.listener(port)(None, denied))
            denied.transport.abort.assert_called_once()
        self.assertEqual(self.connect.await_count, 2)
        blocked = [json.loads(line) for line in (self.batch/'n3-rejects.jsonl').read_bytes().splitlines()]
        self.assertEqual([v['rejected'] for v in blocked], [1, 2, 3])
        self.assertEqual([v['port'] for v in blocked], [38443, 38444, 38444])
        self.clock.monotonic_ns.return_value += 1_800_000_000_000
        await gate.poll()  # Elapsed time alone must never restore access.
        self.assertTrue(gate.blocked)
        self.command(gate, 'resume')
        await gate.poll()
        resumed = self.data('resume-ack')
        self.assertEqual(resumed['mono_ms'] - cut['mono_ms'], 1_800_000)
        self.assertEqual((resumed['aborted'], resumed['rejected'], resumed['rejected_38443'],
                          resumed['rejected_38444']), (2, 3, 1, 2))
        self.assertFalse(gate.blocked)
        await gate.poll()
        self.assertEqual(self.data('resume-ack'), resumed)
        self.connect.side_effect = OSError()
        gate.listener(38444)(asyncio.StreamReader(), FakeWriter(self.peer))
        await asyncio.sleep(0)
        self.assertEqual(self.connect.await_count, 3)
        await gate.block()

    async def test_cut_cancels_unstarted_accept_and_connecting_client(self):
        gate = self.begin()
        pending, accepted = FakeWriter(self.peer), FakeWriter(self.peer)
        started = asyncio.Event()

        async def delayed(*_):
            started.set()
            await asyncio.Future()

        self.connect.side_effect = delayed
        gate.listener(38444)(None, pending)
        await asyncio.wait_for(started.wait(), 1)
        gate.listener(38443)(None, accepted)
        self.command(gate, 'cut')
        await gate.poll()
        self.assertEqual(self.data('cut-ack')['aborted'], 2)
        accepted.transport.abort.assert_called_once()
        pending.transport.abort.assert_called_once()
        self.assertEqual(self.connect.await_count, 1)

    async def test_other_clients_keep_original_route(self):
        gate = self.begin()
        self.command(gate, 'cut')
        await gate.poll()
        with patch.object(tls, 'handle', new_callable=AsyncMock) as forward:
            for addr in (live.VM_HOST, self.other):
                client = FakeWriter(addr)
                await gate.listener(38443)('reader', client)
                forward.assert_awaited_with('reader', client, 38443)
                client.transport.abort.assert_not_called()
            outsider = FakeWriter('127.0.0.1')
            gate.listener(38444)(None, outsider)
            outsider.close.assert_called_once()
            self.assertEqual(forward.await_count, 2)

    async def test_gate_cannot_resume_early_even_if_wall_clock_jumps(self):
        gate = self.begin()
        self.command(gate, 'cut')
        await gate.poll()
        self.command(gate, 'resume')
        self.clock.monotonic_ns.return_value += 1_799_999_999_999
        self.clock.time_ns.return_value += 9_000_000_000_000
        with self.assertRaisesRegex(RuntimeError, 'too early'):
            await gate.poll()
        self.assertTrue(gate.blocked)
        self.assertFalse((self.batch/'n3-resume-ack.json').exists())
        with self.assertRaisesRegex(ValueError, 'already used'):
            self.gate()

    async def test_malformed_command_fails_closed_without_resume(self):
        gate = self.begin()
        self.command(gate, 'cut')
        await gate.poll()
        command = self.batch/'n3-resume.json'
        self.clock.monotonic_ns.return_value += 1_810_000_000_000
        for raw in [b'{}', b'x'*1024, b'{"session_id":"old","action":"resume"}',
                    ('{"session_id":"' + gate.session_id + '","action":"resume","action":"resume"}').encode()]:
            command.write_bytes(raw)
            with self.assertRaises(ValueError):
                await gate.poll()
            self.assertTrue(gate.blocked)
        self.assertFalse((self.batch/'n3-resume-ack.json').exists())

    async def test_resume_before_cut_is_rejected(self):
        gate = self.begin()
        resume = self.command(gate, 'resume')
        with self.assertRaisesRegex(RuntimeError, 'before cut'):
            await gate.poll()
        self.assertFalse((self.batch/'n3-resume-ack.json').exists())
        resume.unlink()

    async def test_missing_cut_command_and_log_are_not_recreated(self):
        gate = self.begin()
        cut = self.command(gate, 'cut')
        await gate.poll()
        cut.unlink()
        with self.assertRaisesRegex(RuntimeError, 'removed'):
            await gate.poll()
        gate.log.unlink()
        with self.assertRaises(OSError):
            await gate.poll()
        self.assertTrue(gate.blocked)

    async def test_resume_ack_failure_leaves_closed(self):
        gate = self.begin()
        self.command(gate, 'cut')
        await gate.poll()
        self.clock.monotonic_ns.return_value += 1_801_000_000_000
        self.command(gate, 'resume')
        ack = self.batch/'n3-resume-ack.json'
        ack.write_bytes(b'prior')
        with self.assertRaises(FileExistsError):
            await gate.poll()
        self.assertTrue(gate.blocked)
        self.assertEqual(ack.read_bytes(), b'prior')

    async def test_no_external_paths_or_unauthorized_controls(self):
        for root, host, peers, tag, target in [
                (self.root, '0.0.0.0', self.peers, self.tag, self.peer),
                (self.root, live.HOST, self.peers, self.tag, '127.0.0.1'),
                (self.root, live.HOST, self.peers - {self.peer}, self.tag, self.peer),
                (self.root, live.HOST, self.peers | {'10.0.0.1'}, self.tag, self.peer),
                (self.root, live.HOST, self.peers, '../AA', self.peer),
                (self.root, live.HOST, self.peers, 'UNKNOWN', self.peer),
                (self.root/'../live06', live.HOST, self.peers, self.tag, self.peer),
                (self.base/'live99', live.HOST, self.peers, self.tag, self.peer)]:
            with self.assertRaises((ValueError, OSError)):
                await tls.local_link(root, host, peers, n3=(tag, target))
        self.listen.assert_not_called()
        (self.batch/'plan.json').unlink()
        with self.assertRaises(FileNotFoundError):
            self.gate()
        (self.batch/'plan.json').touch()
        (self.batch/'n3-cut.json').touch()
        with self.assertRaisesRegex(ValueError, 'already used'):
            self.gate()

    async def test_cannot_read_hardlinked_command(self):
        gate = self.begin()
        cut = self.command(gate, 'cut')
        os.link(cut, self.base/'stale.json')
        with self.assertRaises(ValueError):
            await gate.poll()
        self.assertFalse((self.batch/'n3-cut-ack.json').exists())

    async def test_normal_link_has_no_command_channel_or_n3_artifacts(self):
        (self.root/('stop-' + live.HOST)).touch()
        with patch.object(tls, 'N3Gate') as gate, patch.object(tls, 'close_listeners') as close, \
                patch('builtins.print'):
            await tls.local_link(self.root, live.HOST, self.peers)
            gate.assert_not_called()
            self.assertEqual([c.args[1:] for c in self.listen.await_args_list],
                             [(live.HOST, port) for port in tls.PORTS])
            close.assert_awaited_once()
            self.assertEqual(list(self.batch.glob('n3-*')), [])

    async def test_n3_listener_shutdown_while_offline_does_not_resume(self):
        async def drive(_delay):
            ack = self.batch/'n3-cut-ack.json'
            if not ack.exists():
                hello = self.data('ready')
                (self.batch/'n3-cut.json').write_text(json.dumps(
                    dict(session_id=hello['session_id'], action='cut')))
            elif not (self.root/'stop').exists():
                for call in self.listen.await_args_list:
                    call.args[0](None, FakeWriter(self.peer))
                (self.root/'stop').touch()

        with patch.object(tls.asyncio, 'sleep', side_effect=drive), patch.object(tls, 'close_listeners') as close, \
                patch('builtins.print'):
            await tls.relay_main([str(self.root), live.HOST, *self.peers, '--n3', self.tag, self.peer])
            close.assert_awaited_once()
        self.connect.assert_not_called()
        self.assertEqual(len((self.batch/'n3-rejects.jsonl').read_bytes().splitlines()), 2)
        self.assertFalse((self.batch/'n3-resume-ack.json').exists())
        with self.assertRaisesRegex(ValueError, 'already used'):
            await tls.local_link(self.root, live.HOST, self.peers, n3=(self.tag, self.peer))
        self.assertEqual(self.listen.await_count, 2)

    async def test_worker_gate_mappings_do_not_fallback_or_interrupt_lan(self):
        # An upstream refusal is terminal for that socket. No alternate port.
        self.connect.side_effect = OSError('offline fixture')
        sockets = [Mock(), Mock()]
        self.socket.socket.side_effect = sockets
        pause = asyncio.sleep
        step = 0

        async def drive(_delay):
            nonlocal step
            if step >= 3:
                return
            calls = self.listen.await_args_list
            self.assertEqual(len(calls), 4)
            self.assertEqual([c.args[1:] for c in calls[2:]], [(live.HOST, 38443), (live.HOST, 38444)])
            for i, sock in enumerate(sockets):
                sock.bind.assert_called_once_with(('127.0.0.1', 38445+i))
                if os.name == 'nt':
                    sock.setsockopt.assert_called_once_with(self.socket.SOL_SOCKET, self.socket.SO_EXCLUSIVEADDRUSE, 1)
                self.assertEqual(calls[i].kwargs, dict(sock=sock, start_serving=False))
            steps = ['ready', 'cut-ack', 'resume-ack']
            ack = self.data(steps[step])
            if step == 2:
                self.assertEqual((ack['rejected'], ack['rejected_38443'], ack['rejected_38444']), (2, 1, 1))
            for i in range(2):
                local = calls[i].args[0]
                client = FakeWriter('127.0.0.1')
                local(None, client)
                if step == 1:
                    client.transport.abort.assert_called_once()
                wrong = FakeWriter(self.peer)
                local(None, wrong)
                wrong.close.assert_called_once()
                # LAN connections still go to the normal TLS endpoint.
                lan = calls[2+i].args[0]
                other = FakeWriter(self.peer)
                await lan('lan reader', other)
                forward.assert_awaited_with('lan reader', other, 38443+i)
                loop = FakeWriter('127.0.0.1')
                await lan(None, loop)
                loop.close.assert_called_once()
            await pause(0)
            self.assertEqual([c.args for c in self.connect.await_args_list],
                             [('127.0.0.1', 38443), ('127.0.0.1', 38444)] * (2 if step == 2 else 1))
            if step < 2:
                action = ('cut', 'resume')[step]
                self.clock.monotonic_ns.return_value += 1_801_000_000_000
                (self.batch/f'n3-{action}.json').write_text(json.dumps(
                    dict(session_id=ack['session_id'], action=action)))
            else:
                (self.root/('stop-' + live.HOST)).touch()
            step += 1

        with patch.object(tls.asyncio, 'sleep', side_effect=drive), patch.object(tls, 'close_listeners') as close, \
                patch.object(tls, 'handle', new_callable=AsyncMock) as forward, patch('builtins.print'):
            await tls.relay_main([str(self.root), live.HOST, *self.peers, '--n3-local', self.tag])
            self.assertEqual(step, 3)
            self.assertEqual(forward.await_count, 6)
            close.assert_awaited_once()
        blocked = [json.loads(line) for line in (self.batch/'n3-rejects.jsonl').read_bytes().splitlines()]
        self.assertEqual([entry['port'] for entry in blocked], [38443, 38444])

    async def test_busy_local_port_aborts_before_ready_and_closes_only_owned_sockets(self):
        held = Mock(wait_closed=AsyncMock(), start_serving=AsyncMock())
        self.listen.return_value = held
        own, busy = Mock(), Mock()
        busy.bind.side_effect = OSError('occupied')
        self.socket.socket.side_effect = [own, busy]
        with self.assertRaisesRegex(OSError, 'occupied'):
            await tls.local_link(self.root, live.HOST, self.peers, n3_local=self.tag)
        held.start_serving.assert_not_called()
        held.close.assert_called_once()
        held.wait_closed.assert_awaited_once()
        busy.close.assert_called_once()
        self.assertEqual(self.socket.socket.call_count, 2)
        self.listen.assert_awaited_once()
        self.connect.assert_not_called()
        self.assertFalse((self.batch/'n3-ready.json').exists())
        # Do not reuse an incomplete claim, even if the port becomes free.
        with self.assertRaisesRegex(ValueError, 'already used'):
            await tls.local_link(self.root, live.HOST, self.peers, n3_local=self.tag)
        self.assertEqual(self.socket.socket.call_count, 2)

    async def test_worker_mode_cannot_choose_arbitrary_peers_ports_or_bypass_batch_guard(self):
        args = [str(self.root), live.HOST, *self.peers]
        for command in [
                [str(self.root), '--n3-local', self.tag],
                args + ['--n3', self.tag, self.peer, '--n3-local', self.tag],
                args + ['--n3-local', self.tag, '--n3', self.tag, self.peer],
                args + ['--n3-local', self.tag, '38443'],
                args + ['--n3-local', self.tag, '--n3-local', self.tag],
                args + ['--n3-local', '../XX'],
                args + ['--n3-local', 'MISSING'],
                args + ['--n3', self.tag, '127.0.0.1'],
                args + ['127.0.0.1', '--n3-local', self.tag],
                [str(self.root), '127.0.0.1', *self.peers, '--n3-local', self.tag]]:
            with self.assertRaises((OSError, ValueError)):
                await tls.relay_main(command)
        with self.assertRaises(ValueError):
            await tls.local_link(self.root, live.HOST, self.peers, (self.tag, self.peer), n3_local=self.tag)
        with self.assertRaises(ValueError):
            tls.N3Gate(self.root, live.HOST, self.peers, self.tag, self.peer, local_worker=True)
        gate = tls.N3Gate(self.root, live.HOST, self.peers, self.tag, '127.0.0.1', local_worker=True)
        for port in (0, 38443, 38444, 38447):
            with self.assertRaises(ValueError):
                await tls._worker_listener(gate, port)
        with self.assertRaises(ValueError):
            gate.listener(38445)
        self.socket.socket.assert_not_called()
        self.listen.assert_not_called()

    async def test_cli_keeps_default_link_and_never_enables_n3_on_loopback(self):
        root = str(self.root)
        with patch.object(tls, 'serve', new_callable=AsyncMock) as loop, \
                patch.object(tls, 'local_link', new_callable=AsyncMock) as link:
            await tls.relay_main([root])
            loop.assert_awaited_once_with(self.root)
            await tls.relay_main([root, live.HOST, *self.peers])
            link.assert_awaited_with(self.root, live.HOST, self.peers, n3=None)
            await tls.relay_main([root, live.HOST, *self.peers, '--n3', self.tag, self.peer])
            link.assert_awaited_with(self.root, live.HOST, self.peers, n3=(self.tag, self.peer))
            for args in [[root, '--n3', self.tag, self.peer], [root, live.HOST, self.peer, '--n3']]:
                with self.assertRaises(ValueError):
                    tls.relay_main(args)


if __name__ == '__main__':
    unittest.main()
