import asyncio
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from scripts import acceptance_live as live
from scripts import acceptance_tls as tls


class ListenerShutdown(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(hasattr(asyncio.Server, 'abort_clients'), 'requires Python 3.13')
    async def test_two_idle_streams_cannot_keep_either_listener_open(self):
        opened = asyncio.Queue()
        done = asyncio.Queue()

        async def hold(reader, writer):
            opened.put_nowait(True)
            try:
                await reader.read()
            except (ConnectionError, OSError):
                pass
            finally:
                writer.close()
                done.put_nowait(True)

        servers, clients = [], []
        try:
            for _ in range(2):
                server = await asyncio.start_server(hold, '127.0.0.1', 0)
                servers.append(server)
                _, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
                clients.append(writer)
                await asyncio.wait_for(opened.get(), 3)
            await asyncio.wait_for(tls.close_listeners(servers), 3)
            for server in servers:
                self.assertFalse(server.is_serving())
                self.assertFalse(server.sockets)
                await asyncio.wait_for(done.get(), 3)
        finally:
            for writer in clients:
                writer.close()
            for server in servers:
                server.close()
                server.abort_clients()

    async def test_close_both_before_draining_either(self):
        order = []

        class Listener:
            def close(self):
                order.append('close')

            async def wait_closed(self):
                order.append('wait')

        await tls.close_listeners([Listener(), Listener()])
        self.assertEqual(order, ['close', 'close', 'wait', 'wait'])


class OwnedRelayShutdown(unittest.TestCase):
    def test_timeout_stays_visible_and_owned_child_is_reaped(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            child = Mock()
            child.wait.side_effect = [subprocess.TimeoutExpired('relay', 15), 1]
            child.poll.return_value = None
            with self.assertRaises(subprocess.TimeoutExpired):
                live.stop_link(root, child)
            child.kill.assert_called_once_with()
            self.assertEqual(child.wait.call_count, 2)
            self.assertTrue((root/('stop-'+live.HOST)).is_file())
            self.assertFalse((root/'stop').exists())

    def test_never_kill_after_exit(self):
        with TemporaryDirectory() as directory:
            for code in [1, 0]:
                child = Mock()
                child.wait.return_value = child.poll.return_value = code
                if code:
                    with self.assertRaises(RuntimeError):
                        live.stop_link(Path(directory), child)
                else:
                    live.stop_link(Path(directory), child)
                child.kill.assert_not_called()
