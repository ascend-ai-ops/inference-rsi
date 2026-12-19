"""Synthetic scheduler traces for the per-request processor cancellation check."""
from hashlib import sha256
import unittest

from omni.processor_guard_check import verify


def digest(value):
    return sha256(value.encode()).hexdigest()


def empty():
    return dict(pending=[], queued=[], counts={}, claims={}, aborts=[],
                speculative=[], cancelled=0, outputs=0)


def arm(guarded, interleave=False):
    events = []

    def add(key, steps):
        lane = 'text' if key == 'w' else 'image'
        events.extend([step, lane, key] for step in steps.split())

    guard = 'guard ' if guarded else ''
    begin = 'route put get dispatch start '
    finish = 'done publish retire'
    for key in 'qrsu':
        add(key, begin + 'load prompt')
        if key == 'r':
            add(key, guard + 'call')
    add('v', 'route put')
    add('q', 'before abort')
    if interleave:
        add('v', 'get dispatch')
        add('q', 'after')
    else:
        add('q', 'after')
        add('v', 'get dispatch')
    add('r', 'before abort after')
    add('q', 'release guard skip done retire' if guarded else 'release call return done retire')
    add('v', 'start load prompt ' + guard + 'call return ' + finish)
    add('w', begin + finish)
    add('r', 'release return done retire')
    for key in 'su':
        add(key, 'release ' + guard + 'call return ' + finish)
    for key in 'vsuw':
        add(key, 'drain')
    checks = {key: 'aborted' if key == 'q' else 'pending' for key in 'qrsuv'}
    calls = {key: [digest('first,second')] for key in 'qrsuv'}
    if guarded:
        calls['q'] = []
    return dict(limits=dict(image=4, text=1), joined=True, events=events,
                workers=dict(q=1, r=2, s=3, u=4, v=1, w=5),
                final=dict(image=empty(), text=empty()),
                ownership={key: [True] * 4 for key in 'qr'},
                checks=checks if guarded else {}, calls=calls,
                results={key: digest(key) for key in 'suvw'})


def pair():
    return dict(control=arm(False), candidate=arm(True))


class ProcessorGuardTests(unittest.TestCase):
    def test_both_dispatch_interleavings(self):
        for control in (False, True):
            for candidate in (False, True):
                with self.subTest(control=control, candidate=candidate):
                    trace = dict(control=arm(False, control), candidate=arm(True, candidate))
                    self.assertEqual(verify(trace)['verdict'], 'supported')

    def test_inconsistent_control_cannot_validate_candidate(self):
        trace = pair()
        trace['control']['calls']['q'] = [digest('different control input')]
        self.assertEqual(verify(trace)['verdict'], 'undetermined')
        trace = pair()
        del trace['control']['calls']['q']
        self.assertEqual(verify(trace)['verdict'], 'undetermined')
        trace = pair()
        trace['control']['events'].remove(['call', 'image', 'q'])
        self.assertEqual(verify(trace)['verdict'], 'undetermined')

    def test_missing_record_is_not_a_skip(self):
        for side in ('control', 'candidate'):
            for key in ('ownership', 'workers', 'joined', 'final', 'calls', 'checks', 'results'):
                with self.subTest(side=side, key=key):
                    trace = pair()
                    del trace[side][key]
                    self.assertEqual(verify(trace)['verdict'], 'undetermined')
        for step, key in [('load', 'q'), ('prompt', 'q'), ('after', 'r'), ('guard', 's'),
                          ('retire', 'v'), ('dispatch', 'v'), ('drain', 'w')]:
            with self.subTest(step=step, key=key):
                trace = pair()
                lane = 'text' if key == 'w' else 'image'
                trace['candidate']['events'].remove([step, lane, key])
                self.assertEqual(verify(trace)['verdict'], 'undetermined')

    def test_missing_future_identity_or_guard_read(self):
        for key in 'qr':
            trace = pair()
            del trace['candidate']['ownership'][key]
            self.assertEqual(verify(trace)['verdict'], 'undetermined')
            trace = pair()
            del trace['candidate']['checks'][key]
            self.assertEqual(verify(trace)['verdict'], 'undetermined')

    def test_early_cancel_cannot_call_processor(self):
        trace = pair()
        arm_data = trace['candidate']
        events = arm_data['events']
        i = events.index(['skip', 'image', 'q'])
        events[i:i+1] = [['call', 'image', 'q'], ['return', 'image', 'q']]
        arm_data['calls']['q'] = trace['control']['calls']['q'].copy()
        self.assertEqual(verify(trace)['verdict'], 'refuted')

    def test_late_cancel_cannot_claim_a_skip(self):
        trace = pair()
        events = trace['candidate']['events']
        events.insert(events.index(['done', 'image', 'r']), ['skip', 'image', 'r'])
        self.assertEqual(verify(trace)['verdict'], 'refuted')

    def test_changed_arguments_or_result(self):
        for key in 'rsuv':
            with self.subTest(arguments=key):
                trace = pair()
                trace['candidate']['calls'][key] = [digest('second,first')]
                self.assertEqual(verify(trace)['verdict'], 'refuted')
        for key in 'suvw':
            with self.subTest(result=key):
                trace = pair()
                trace['candidate']['results'][key] = digest('wrong')
                self.assertEqual(verify(trace)['verdict'], 'refuted')

    def test_cancelled_result_leak(self):
        for key in 'qr':
            with self.subTest(key=key):
                trace = pair()
                events = trace['candidate']['events']
                events.insert(events.index(['retire', 'image', key]), ['publish', 'image', key])
                self.assertEqual(verify(trace)['verdict'], 'refuted')

    def test_stale_state(self):
        trace = pair()
        trace['candidate']['final']['image']['cancelled'] = 1
        self.assertEqual(verify(trace)['verdict'], 'refuted')

    def test_successor_must_reuse_released_worker(self):
        trace = pair()
        trace['candidate']['workers']['v'] = 6
        self.assertEqual(verify(trace)['verdict'], 'refuted')
