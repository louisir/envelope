import unittest
from unittest.mock import patch

from scripts import acceptance_live_monotonic as mono


class ParallelProbes(unittest.TestCase):
    def setUp(self):
        self.sessions = {d: str(i)*32 for i, d in enumerate(mono.DEVICES)}
        self.clocks = {d: [dict(mono_session=self.sessions[d], device_ms=1000,
                                host_send_ms=1100, host_receive_ms=1120)] for d in mono.DEVICES}
        self.send = dict(type='send', text='LAB1', logical_message_id='m', click_mono_ms=1000,
                         feedback_mono_ms=1040, queued_mono_ms=1080, mono_session=self.sessions['U-A'],
                         envelope_ids={'key'+str(i): d+'1' for i, d in enumerate(mono.DEVICES) if d != 'U-A'})
        self.inventory = {d+'1': dict(recipient=d, sender='U-A', state='delivered', verified_delivered=True)
                          for d in mono.DEVICES if d != 'U-A'}
        self.events = {'U-A': [self.send]}
        for d in set(mono.DEVICES)-{'U-A'}:
            self.events[d] = [dict(type='receive', text='LAB1', logical_message_id='m', envelope_id=d+'1',
                                   direction='outgoing' if d == 'U-W' else 'incoming', stored_mono_ms=1250,
                                   visible_mono_ms=1300, ack_mono_ms=1500, mono_session=self.sessions[d])]

    def sample(self):
        return mono.split_sample('U-A', 'LAB1', self.events, self.clocks, self.inventory)

    def test_include_first_attempt_and_separate_definite_from_possible_overruns(self):
        initial = self.sample()
        rows = [initial, dict(initial, upper=1000), dict(initial, lower=1000, upper=1001),
                dict(initial, lower=1001, upper=1020)]
        summary = mono.source_summary(rows, self.clocks['U-A'])
        self.assertEqual(summary['first'], initial)
        self.assertEqual(summary['over_1s_upper'], 2)
        self.assertEqual(summary['over_1s_lower'], 1)
        self.assertEqual(summary['upper']['missing'], 0)
        rows[0] = {}
        summary = mono.source_summary(rows, self.clocks['U-A'])
        self.assertIsNone(summary['first'])
        self.assertEqual(summary['upper']['missing'], 1)

    def test_requires_verified_unique_delivery_targets(self):
        for changed in (dict(verified_delivered=False), dict(sender='V-A'), dict(recipient='V-W')):
            with patch.dict(self.inventory['V-A1'], changed), self.assertRaises(ValueError):
                self.sample()

    def test_probe_rounds_outward_and_drops_extra_data(self):
        with patch.object(mono.time, 'monotonic_ns', side_effect=[1100001, 2010000]):
            result = mono.probe(lambda: dict(mono_ms=55, mono_session='a'*32, extra='private'))
        self.assertEqual(result, dict(host_send_ms=1, host_receive_ms=3, device_ms=55, mono_session='a'*32))

    def test_session_restart_or_controller_clock_jump(self):
        group = {d: clocks[0] for d, clocks in self.clocks.items()}
        mono.validate_group(group, None)
        for changed in (dict(mono_session='a'*32), dict(device_ms=1), dict(host_send_ms=1110)):
            new = {d: dict(c, host_send_ms=1500, host_receive_ms=1520, device_ms=1400)
                   for d, c in group.items()}
            new['V-A'].update(changed)
            with self.assertRaises(ValueError):
                mono.validate_group(new, group)

    def test_worst_upper_bound_no_symmetric_rtt_assumption(self):
        self.assertEqual(self.sample(), dict(feedback=40, queue=80, lower=277, upper=323, ambiguous_order=0))
        self.events['V-W'][0]['stored_mono_ms'] = 1085
        self.assertEqual(self.sample()['ambiguous_order'], 1)

    def test_foreign_stale_missing_duplicate_or_inverted_read_fails(self):
        original = self.events['V-A'][0]
        for changed in (dict(mono_session='0'*32), dict(ack_mono_ms=61001), dict(visible_mono_ms=None),
                        dict(visible_mono_ms=1200), dict(envelope_id='wrong')):
            self.events['V-A'] = [dict(original, **changed)]
            with self.assertRaises(ValueError):
                self.sample()
        self.events['V-A'] = [original, original]
        with self.assertRaises(ValueError):
            self.sample()
