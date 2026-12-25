"""Pure routing and evidence checks. No live fixture, sockets or device access."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from scripts import acceptance_live as live, acceptance_tls as tls
from scripts import acceptance_live_offline as offline
from scripts.acceptance_live_outage import evidence_ports


def fixture(numbers=(1, 2, 3)):
    members = [dict(node_id=f'S{i}', public_url=f'https://127.0.0.1:{tls.LAB_PORTS[i-1]}/')
               for i in numbers]
    trust = dict(cluster_id='lab-routes', admin_public='test-public',
                 bootstrap_urls=[m['public_url'] for m in members])
    ready = dict(trust, config=dict(cluster_id=trust['cluster_id'], business_nodes=members),
                 **{f's{i}_url': f'http://127.0.0.1:{50000+i}' for i in numbers})
    return ready, dict(copy.deepcopy(trust), tls_sha256='0'*64)


class DynamicRoutes(unittest.TestCase):
    def test_dual_and_extended_routes_verified_before_use(self):
        with patch.object(tls, 'NativeVerifier') as verifier:
            for numbers in [(1, 2), (1, 2, 3), (1, 2, 3, 4), (3, 102)]:
                ready, trust = fixture(numbers)
                self.assertEqual(tls.verified_routes(ready, trust),
                                 [(f'S{i}', tls.LAB_PORTS[i-1], 50000+i) for i in numbers])
                call = verifier.return_value.call.call_args.kwargs
                self.assertEqual((call['op'], call['admin_public'], call['config']),
                                 ('verify_config', 'test-public', ready['config']))
            verifier.return_value.call.side_effect = ValueError('invalid signature')
            with self.assertRaisesRegex(ValueError, 'invalid signature'):
                tls.verified_routes(ready, trust)

    def test_invalid_routes_never_reach_a_listener_or_cluster_probe(self):
        for wrong in ('https://example.org/', 'http://127.0.0.1:0', 'http://127.0.0.1:38445',
                      'http://127.0.0.1:38447', 'http://127.0.0.1:38547', 'http://user@127.0.0.1:50220',
                      'http://127.0.0.1:50001', 'http://127.0.0.1:50003/', 'http://[::1]:50003'):
            ready, trust = fixture()
            ready['s3_url'] = wrong
            if wrong == 'http://127.0.0.1:50003/':
                ready['config']['business_nodes'][2]['public_url'] = 'https://127.0.0.1:38445/'
            with self.subTest(wrong=wrong), patch.object(tls, 'NativeVerifier'), \
                    patch.object(live, 'read', side_effect=[ready, trust]), \
                    patch.object(live, 'check_node') as probe, self.assertRaises(RuntimeError):
                live.check_cluster(Path('bad-run'))
            probe.assert_not_called()

    def test_bootstrap_must_match_the_complete_signed_list(self):
        for change in ('bootstrap', 'scope', 'duplicate', 'reserved', 'pin'):
            ready, trust = fixture()
            if change == 'scope':
                ready['config']['cluster_id'] = 'other'
            elif change == 'bootstrap':
                trust['bootstrap_urls'].pop()
            elif change == 'duplicate':
                ready['config']['business_nodes'][2] = ready['config']['business_nodes'][1]
            elif change == 'reserved':
                ready['config']['business_nodes'][2]['node_id'] = 'S103'
            else:
                trust['tls_sha256'] = 'invalid'
            with self.subTest(change=change), patch.object(tls, 'NativeVerifier'), self.assertRaises(ValueError):
                tls.verified_routes(ready, trust)

    def test_cluster_checks_each_plain_and_pinned_route(self):
        ready, trust = fixture((1, 2, 3, 4))
        with patch.object(tls, 'NativeVerifier'), patch.object(live, 'read', side_effect=[ready, trust]), \
                patch('ssl.SSLContext'), patch('http.client.HTTPSConnection') as https, \
                patch('http.client.HTTPConnection') as http, patch.object(live, 'check_node') as probe:
            live.check_cluster(Path('test-run'))
        self.assertEqual([c.args[1] for c in https.call_args_list], [38443, 38444, 38447, 38448])
        self.assertEqual([c.args[1] for c in http.call_args_list], [50001, 50002, 50003, 50004])
        self.assertEqual([c.args[-1] for c in probe.call_args_list[1::2]], ['0'*64]*4)

    def test_dynamic_cut_counters_are_complete_and_stable(self):
        def event(action, stamp, denied):
            return dict(session_id='c'*32, action=action, mono_ms=stamp, wall_ms=stamp,
                        aborted=0, rejected=denied, rejected_38443=0, rejected_38444=0,
                        rejected_38447=denied, ports=[38443, 38444, 38447])
        rows = {'n3-ready.json': event('ready', 0, 0), 'n3-cut-ack.json': event('cut', 1000, 0),
                'n3-resume-ack.json': event('resume', 1802000, 1)}
        outage = dict(offline_mono_ms=1000, offline_ms=1000, online_mono_ms=1802000,
                      online_ms=1802000, denied=1)
        record = dict(event('reject', 2000, 1), port=38447)
        for change in (dict(ports=[38443, 38444]), dict(rejected_38447=0),
                       dict(rejected_38547=0), dict(rejected_38447=True)):
            with self.assertRaises(ValueError):
                evidence_ports(record | change)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            rows['n3-rejects.jsonl'] = json.dumps(record).encode()+b'\n'
            for name in rows:
                (path/name).touch()
            self.assertEqual(offline._relay(path, rows.__getitem__, outage, {})['rejected_38447'], 1)
            rows['n3-rejects.jsonl'] = json.dumps(record | {'port': 38443}).encode()+b'\n'
            with self.assertRaises(ValueError):
                offline._relay(path, rows.__getitem__, outage, {})


class GateRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_existing_tls_pin_cannot_be_replaced(self):
        with TemporaryDirectory() as tmp, patch.object(live, 'BASE', Path(tmp).resolve()), \
                patch.object(tls.asyncio, 'start_server', new_callable=AsyncMock) as listen, \
                patch.object(tls, 'NativeVerifier'), \
                patch.object(tls, 'certificate', return_value=(Mock(), '1'*64)), \
                patch.object(tls.x509, 'load_pem_x509_certificate') as cert:
            root = live.BASE/'live08'
            ready, trust = fixture()
            (root/'cluster').mkdir(parents=True)
            (root/'cluster/ready.json').write_text(json.dumps(ready))
            (root/'config.json').write_text(json.dumps(trust))
            (root/'lab.pem').write_bytes(b'test')
            cert.return_value.public_bytes.return_value = b'test'
            with self.assertRaisesRegex(ValueError, 'pin changed'):
                await tls.serve(root)
            with self.assertRaisesRegex(ValueError, 'pin changed'):
                await tls.local_link(root, live.HOST, {live.VM_HOST})
            listen.assert_not_called()
            self.assertEqual(json.loads((root/'config.json').read_bytes()), trust)

    async def test_only_the_signed_ports_can_be_gated(self):
        with TemporaryDirectory() as tmp, patch.object(live, 'BASE', Path(tmp).resolve()):
            root = live.BASE/'live08'
            batch = root/'batch-DYNAMIC'
            batch.mkdir(parents=True)
            (batch/'plan.json').write_text('{}')
            gate = tls.N3Gate(root, live.HOST, {live.VM_HOST}, 'DYNAMIC', tls.LOOPBACK,
                              local_worker=True, ports=(38443, 38444, 38447, 38546))
            self.assertEqual(gate.worker_ports, {38445: 38443, 38446: 38444, 38547: 38447, 38646: 38546})
            with self.assertRaises(ValueError):
                gate.listener(38448)
            gate.ready()
            await gate.block()
            writer = Mock()
            writer.get_extra_info.return_value = ('127.0.0.1', 8000)
            gate.listener(38447)(None, writer)
            writer.transport.abort.assert_called_once()
            row = json.loads(gate.log.read_bytes())
            self.assertEqual(evidence_ports(row), (38443, 38444, 38447, 38546))
            self.assertEqual(row['rejected_38447'], 1)

    async def test_invalid_lan_or_dynamic_fixture_fails_before_any_bind(self):
        with TemporaryDirectory() as tmp, patch.object(live, 'BASE', Path(tmp).resolve()), \
                patch.object(tls.asyncio, 'start_server', new_callable=AsyncMock) as listen, \
                patch.object(tls, '_link_ports', side_effect=ValueError('invalid fixture')) as ports:
            root = live.BASE/'live08'
            for host, peers in [('0.0.0.0', {live.VM_HOST}), (live.HOST, {'192.168.30.254'})]:
                with self.assertRaises(ValueError):
                    await tls.local_link(root, host, peers)
            ports.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'invalid fixture'):
                await tls.local_link(root, live.HOST, {live.VM_HOST})
            listen.assert_not_called()
