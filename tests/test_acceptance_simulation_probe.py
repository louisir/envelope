"""Synthetic host and volume records. No SSH connection is opened."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import acceptance_simulation_probe as sim


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.host = dict(host='MOCKPC', os='10.0.26100.0', workers=0, simulation=0, x64=True,
                         volumes=[dict(name=vol, free=11*sim.GIB, total=100*sim.GIB) for vol in 'CD'])
        self.profiles = {name: dict(host=f'192.168.8.{i}', machine=f'MOCKPC{i}',
                                     user='test', host_ed25519=f'pin{i}', identity='private')
                         for i, name in enumerate(sim.HOSTS, 1)}

    def check(self):
        return sim.summarize(json.dumps(self.host), 'mockpc')

    def test_storage_and_anonymous_result(self):
        report = self.check()
        self.assertTrue(report['checks_ok'])
        self.assertNotIn('MOCKPC', json.dumps(report))
        self.host['volumes'][1]['total'] = 250*sim.GIB
        self.assertFalse(self.check()['checks_ok'])
        self.host['volumes'][1]['total'] = 100*sim.GIB
        self.host['workers'] = 1
        self.assertFalse(self.check()['checks_ok'])

    def test_missing_duplicate_invalid_or_wrong_host(self):
        for bad in (dict(host='Other'), dict(x64=1), dict(workers=False), dict(os='client'),
                    dict(volumes=self.host['volumes'][:1]), dict(volumes=self.host['volumes'][:1]*2)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sim.summarize(json.dumps(self.host | bad), 'mockpc')

    def test_existing_simulation_is_reported_without_any_process_details(self):
        self.assertFalse(self.check()['simulation_active'])
        self.host['simulation'] = 2
        result = self.check()
        self.assertTrue(result['simulation_active'])
        self.assertNotIn('simulation', result)
        for bad in (False, -1, None, '0'):
            self.host['simulation'] = bad
            with self.assertRaises(ValueError):
                self.check()
        del self.host['simulation']
        with self.assertRaises(ValueError):
            self.check()

    def test_private_distinct_required(self):
        sim.validate(self.profiles)
        for key, value in [('host', '127.0.0.1'), ('host', '192.168.8.2'), ('user', 'invalid user'),
                           ('host_ed25519', 'pin2'), ('machine', 'mockpc2')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                sim.validate(self.profiles | {'sim31': self.profiles['sim31'] | {key: value}})

    def test_no_exceptions_or_config_disclosed_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sim.lab, 'ROOT', Path(tmp)), \
                patch.object(sim, 'read', return_value=self.profiles), \
                patch.object(sim, 'inspect', side_effect=ValueError('secret detail')) as connect, \
                patch.object(sim, 'local_reading', return_value=dict(margin_bytes=sim.GIB)):
            dest = Path(tmp)/'artifacts/acceptance/sim.json'
            self.assertEqual(1, sim.main(['--out', str(dest)]))
            result = dest.read_text(encoding='utf8')
            self.assertNotIn('secret', result)
            self.assertNotIn('192.168', result)
            self.assertEqual(2, sim.main(['--out', str(dest)]))
            self.assertEqual(2, sim.main(['--out', str(Path(tmp)/'elsewhere.json')]))
            self.assertEqual(2, connect.call_count)
            self.assertEqual(result, dest.read_text(encoding='utf8'))


if __name__ == '__main__':
    unittest.main()
