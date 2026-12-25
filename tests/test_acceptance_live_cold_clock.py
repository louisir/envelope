"""Small synthetic clock groups and replica inventories, no lab access."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID

from scripts import acceptance_live_cold_clock as cold


class ColdClockTests(unittest.TestCase):
    def setUp(self):
        self.start = 1500000
        self.probes = {d: dict(mono_session=letter*32, host_send_ms=self.start+20000,
                               host_receive_ms=self.start+20100, device_ms=19000)
                       for d, letter in zip(cold.archive.ALL, 'abcd')}
        self.launches = {d: dict(host_ms=1800000000000, host_mono_ms=self.start) for d in cold.archive.PHONES}
        self.events = {d: [] for d in self.launches}
        inventory = {}
        for d in self.launches:
            for i in range(100):
                eid = str(UUID(int=len(inventory)+1))
                inventory[eid] = dict(state='pending', verified_delivered=False,
                                      recipient=d, sender='V-W', sha256='1'*64)
                self.events[d].append(dict(type='stored', text='private', envelope_id=eid,
                                      mono_session=self.probes[d]['mono_session'], stored_mono_ms=8798+i))
        nodes = {n: dict(node=n, inventory=inventory, envelopes=200, applied_index=200,
                         verified_delivered=0, states={'pending': 200},
                         unresolved=[dict(envelope_id=e) for e in inventory]) for n in ('S1', 'S2')}
        self.before = dict(aligned=True, replicas=nodes, formal_case_passed=False,
                           differences=dict(missing_on_s1=[], missing_on_s2=[], mismatch=[]))

    def summary(self):
        return cold.summarize(self.before, self.events, self.launches, self.probes)

    def test_asymmetric_bounds_launch_rounding_and_duplicate_timestamp_across_ids(self):
        rows = self.events['U-A']
        rows[1]['stored_mono_ms'] = rows[0]['stored_mono_ms']
        rows.append(dict(rows[0], type='ack', ack_mono_ms=12000))
        rows.reverse()
        result = self.summary()
        self.assertTrue(result['complete'])
        self.assertFalse(result['formal_case_passed'])
        self.assertEqual(result['issues'], [])
        for device in result['devices'].values():
            self.assertEqual(device['lower']['max_ms'], 9893)
            self.assertEqual(device['last_store_upper_ms'], 10000)
            self.assertEqual(device['within_10s'], 100)
            self.assertEqual(device['probe_rtt_ms'], 100)

    def test_late_bound_is_reported_even_when_complete(self):
        self.events['U-A'][-1]['stored_mono_ms'] += 1
        result = self.summary()
        self.assertTrue(result['complete'])
        self.assertEqual(result['issues'], ['U-A/last_store_upper'])
        self.assertEqual(result['devices']['U-A']['last_store_upper_ms'], 10001)
        self.assertEqual(result['devices']['U-A']['within_10s'], 99)

    def test_foreign_session_missing_or_duplicate_store_and_conflicting_ack(self):
        rows = self.events['U-A']
        rows[1]['mono_session'] = 'f'*32
        rows.append(dict(rows[2]))
        rows.append(dict(rows[3], type='ack', stored_mono_ms=8900))
        rows[4]['type'] = 'ack'
        rows[5]['stored_mono_ms'] = 19001
        self.events['V-A'].append(rows[6])
        result = self.summary()['devices']['U-A']
        self.assertFalse(result['complete'])
        self.assertEqual(result['stored'], 99)
        self.assertEqual(result['duplicate_stores'], 1)
        self.assertEqual(result['upper']['missing'], 5)
        self.assertIsNone(result['upper']['p95_ms'])
        self.assertIsNone(result['last_store_upper_ms'])
        self.assertIn('foreign_delivery', result['issues'])

    def test_missing_launch_probe_or_stale_clock_cannot_supply_bound(self):
        self.launches['U-A'].pop('host_mono_ms')
        probe = self.probes['V-A']
        for key in ('host_send_ms', 'host_receive_ms', 'device_ms'):
            probe[key] += 60000
        result = self.summary()
        self.assertEqual(result['issues'], ['U-A/missing_host_mono_ms', 'V-A/stale_probe'])
        for row in result['devices'].values():
            self.assertIsNone(row['last_store_upper_ms'])
            self.assertEqual(row['upper']['missing'], 100)
        self.probes = None
        self.assertIn('V-A/missing_probe', self.summary()['issues'])

    def test_probe_must_be_four_devices_valid_and_after_launch(self):
        group = self.probes
        for key, value in (('host_send_ms', self.start-1), ('host_receive_ms', self.start),
                           ('device_ms', True), ('mono_session', 'invalid'), ('extra', 1)):
            self.probes = dict(group, **{'V-W': dict(group['V-W'], **{key: value})})
            with self.assertRaises(ValueError):
                self.summary()
        self.probes = {d: group[d] for d in self.launches}
        with self.assertRaises(ValueError):
            self.summary()

    def test_first_group_only_and_sanitized_input_hashes(self):
        with TemporaryDirectory() as directory:
            batch = Path(directory)/'batch-TEST'
            batch.mkdir()

            def write(name, obj):
                (batch/(name+'.json')).write_text(json.dumps(obj), encoding='utf8')

            write('before', self.before)
            write('recovery-events', self.events)
            for d, launch in self.launches.items():
                write(d+'-launch', launch)
            write('pending-baseline', dict(per_phone=100, envelope_set_sha256=cold.archive.pending_sets(
                self.before['replicas']['S1']['inventory'])))
            write('mono-probe-0001', self.probes)
            self.assertFalse(cold.analyze(batch)['complete'])
            write('mono-probe-0000', self.probes)
            write('plan', dict(samples={'private': 'U-A'}))
            sends = {d: [] for d in self.probes}
            sends['U-A'].append(dict(type='send', text='private', click_mono_ms=19001,
                                    mono_session=self.probes['U-A']['mono_session']))
            write('events', sends)
            result = cold.analyze(batch)
            self.assertTrue(result['complete'])
            self.assertIn('mono-probe-0000.json', result['input_sha256'])
            self.assertNotIn('mono-probe-0001.json', result['input_sha256'])
            for secret in ('private', directory, 'c'*32, self.events['U-A'][0]['envelope_id']):
                self.assertNotIn(secret, json.dumps(result))
            sends['U-A'][0]['click_mono_ms'] = 18999
            write('events', sends)
            with self.assertRaises(ValueError):
                cold.analyze(batch)


if __name__ == '__main__':
    unittest.main()
