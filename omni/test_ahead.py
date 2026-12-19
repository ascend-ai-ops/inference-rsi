"""Independent event clocks for the image admission 4 versus 5 comparison."""
from hashlib import sha256
import unittest

from omni.ahead_check import verify


PINS = ('scheduler', 'entry', 'classifier', 'source', 'binary', 'table')
IMAGES = 'qrsuv'
STEPS = ('put', 'get', 'dispatch', 'start', 'done', 'publish', 'drain')


def digest(label):
    return sha256(label.encode()).hexdigest()


def arm(origin, ahead, batch, wait, idle, expected, tiles, binary):
    # The second image finishes first. The fifth starts at the same time
    # under both limits. The fourth image publishes last despite finishing
    # before the fifth, and the text result arrives later still.
    text = 1000 if idle else 5
    times = {
        'q': (0, 10, 11, 30, 220, 225, 2001),
        'r': (1, 12, 13, 31, 200, 201, 2000),
        's': (2, 14, 15, 32, 300, 301, 2002),
        'u': (3, 16, 17, 33, 310, batch, 2004),
        'v': (4, 40 if ahead else 205, 41 if ahead else 206, 230, 390, 400, 2003),
        'w': (text, text + 55, text + 56, text + wait,
              text + 900, text + 901, 2005),
    }
    events = [[step, 'text' if key == 'w' else 'image', key, origin + ns]
              for key, clock in times.items() for step, ns in zip(STEPS, clock)]
    events.sort(key=lambda row: row[-1])
    return dict(limits=dict(image=5 if ahead else 4, text=1), pools=dict(image=4, text=1),
                drivers=2, binary=binary, active=0, inflight=0 if idle else 5,
                events=events, outputs=expected.copy(), calls=dict.fromkeys(IMAGES, tiles),
                guards=True)


def corpus(small=None, large=None, text_penalty=0, idle_count=0):
    pins = {k: digest('pin/' + k) for k in PINS}
    loads = {'224': [], '7tiles': []}
    origin = 10_000
    for group in range(1, 6):
        for shape, tiles, gains in [('224', 1, small), ('7tiles', 7, large)]:
            for index in range(1, 11):
                offset = len(loads[shape])
                delta = 100 if gains is None else gains[offset]
                label = f'{shape}/{group}/{index}/'
                inputs = {k: digest('input/' + label + k) for k in IMAGES}
                expected = {k: digest('result/' + label + k) for k in IMAGES}
                expected['w'] = digest('query')
                order = 'AB' if index % 2 else 'BA'
                pair = dict(group=group, index=index, order=order, inputs=inputs, expected=expected)
                for name in order.lower():
                    ahead = name == 'b'
                    batch = 700 if ahead else 700 + delta
                    wait = 100 + (text_penalty if ahead and shape == '7tiles' else 0)
                    pair[name] = arm(origin, ahead, batch, wait, offset < idle_count,
                                     expected, tiles, pins['binary'])
                    origin += 5000
                loads[shape].append(pair)
    return dict(pins=pins, loads=loads)


class AheadTests(unittest.TestCase):
    def test_presubmission_does_not_imply_early_execution(self):
        result = verify(corpus())
        self.assertEqual(result['verdict'], 'supported')
        for stats in result['loads'].values():
            for name, dispatch, count, batch in [('a', 206, 0, 800), ('b', 41, 50, 700)]:
                row = stats[name]
                self.assertEqual(row['batch_ns'], batch)
                self.assertEqual(row['first_done_ns'], 200)
                self.assertEqual(row['fifth_dispatch_ns'], dispatch)
                self.assertEqual(row['fifth_start_ns'], 230)
                self.assertEqual(row['dispatch_early'], count)
                self.assertEqual(row['start_early'], 0)
                self.assertEqual(row['result_ns'], 901)
                self.assertEqual(row['wait_ns'], 100)

    def test_forty_wins_and_tied_text_medians_pass(self):
        result = verify(corpus(small=[0] * 10 + [100] * 40, idle_count=10))
        self.assertEqual(result['verdict'], 'supported')
        row = result['loads']['224']
        self.assertEqual(row['wins'], 40)
        self.assertEqual(row['a']['wait_ns'], row['b']['wait_ns'])
        self.assertEqual(row['b']['inflight_hist'], {'0': 10, '5': 40})
        self.assertTrue(row['passed'])

    def test_keep_unblocked_losses(self):
        result = verify(corpus(large=[-1] * 11 + [100] * 39, idle_count=11))
        self.assertEqual(result['verdict'], 'refuted')
        row = result['loads']['7tiles']
        self.assertEqual(row['wins'], 39)
        self.assertEqual(row['delta_ns'], 100)
        self.assertFalse(row['passed'])
        self.assertTrue(result['loads']['224']['passed'])

    def test_exactly_three_mads_is_insufficient(self):
        edge = [20] * 13 + [30] * 24 + [40] * 13
        result = verify(corpus(small=edge, large=[x + 1 for x in edge]))
        self.assertEqual(result['verdict'], 'refuted')
        for shape, center, passed in [('224', 30, False), ('7tiles', 31, True)]:
            row = result['loads'][shape]
            self.assertEqual(row['wins'], 50)
            self.assertEqual(row['delta_ns'], center)
            self.assertEqual(row['mad_ns'], 10)
            self.assertEqual(row['passed'], passed)

    def test_one_nanosecond_text_wait_increase_refutes(self):
        result = verify(corpus(text_penalty=1))
        self.assertEqual(result['verdict'], 'refuted')
        row = result['loads']['7tiles']
        self.assertEqual(row['wins'], 50)
        self.assertEqual(row['b']['wait_ns'], 101)
        self.assertFalse(row['passed'])
        self.assertTrue(result['loads']['224']['passed'])

    def test_order_strata_keep_the_sign_of_a_minus_b(self):
        result = verify(corpus(small=[-10, 90] * 25))
        orders = result['loads']['224']['orders']
        for order, wins, delta in [('AB', 0, -10), ('BA', 25, 90)]:
            row = orders[order]
            self.assertEqual(row['wins'], wins)
            self.assertEqual(row['delta_ns'], delta)
            self.assertEqual(row['mad_ns'], 0)
            self.assertEqual(row['a']['batch_ns'], 700 + delta)
            self.assertEqual(row['b']['dispatch_early'], 25)

    def test_missing_fingerprints_or_arrival_evidence(self):
        for pin in PINS:
            with self.subTest(pin=pin):
                doc = corpus()
                del doc['pins'][pin]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')
        for key in ['active', 'inflight', 'binary']:
            with self.subTest(key=key):
                doc = corpus()
                del doc['loads']['7tiles'][49]['a'][key]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        events = doc['loads']['224'][4]['b']['events']
        events[:] = [row for row in events if row[:3] != ['dispatch', 'image', 'v']]
        self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_call_count_and_output_errors(self):
        for name, key in [('a', 'w'), ('b', 'v')]:
            with self.subTest(name=name, key=key):
                doc = corpus()
                doc['loads']['224'][31][name]['outputs'][key] = digest('incorrect')
                result = verify(doc)
                self.assertEqual(result['verdict'], 'refuted')
                self.assertTrue(result['loads']['224']['errors'])
        doc = corpus()
        doc['loads']['7tiles'][3]['b']['calls']['q'] = 6
        self.assertEqual(verify(doc)['verdict'], 'refuted')


class AheadHarnessTests(unittest.TestCase):
    def test_only_image_limit_changes(self):
        from omni.ahead import schedule
        def constructor(fn,*,max_concurrency):
            return fn,max_concurrency
        for limit in (4,5):
            factory=schedule(constructor,limit)
            self.assertEqual(factory('image',max_concurrency=4),('image',limit))
            self.assertEqual(factory('text',max_concurrency=1),('text',1))

    def test_report_retains_order_and_counterexample(self):
        from omni.ahead import report
        text=report(verify(corpus(text_penalty=1)))
        self.assertIn('AB|',text)
        self.assertIn('BA|',text)
        self.assertIn('文本等待中位数增加',text)
        self.assertIn('0/50',text)
