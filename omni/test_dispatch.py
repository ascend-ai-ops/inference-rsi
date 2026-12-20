"""Synthetic clocks for the three intervals before the first image starts."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omni import dispatch, startup
from omni.dispatch_check import verify
from omni.test_startup import archive


def evidence(ab=None, ba=None):
    # Signed differences in put-to-get, get-to-dispatch and dispatch-to-start.
    samples = {'AB': [(2, 2, 6)] * 25 if ab is None else ab,
               'BA': [(3, -1, 4)] * 25 if ba is None else ba}
    raw = archive(**{order.lower(): [(sum(row), 8) for row in values]
                     for order, values in samples.items()})
    for offset, pair in enumerate(raw['loads']['7tiles']):
        get_delta, dispatch_delta, _ = samples[pair['order']][offset // 2]
        for position, label in enumerate(pair['order'].lower()):
            events = pair[label]['events']
            origin = events[0][-1]
            # The first image to be dispatched is q in both arms, but r
            # starts before q in label A. Text starts before either image.
            for event in events:
                action, lane, key, _ = event
                if lane != 'image' or key == 'v':
                    continue
                if action == 'start' and label == 'b' and key in 'qr':
                    event[2] = 'r' if key == 'q' else 'q'
                if action not in ('get', 'dispatch'):
                    continue
                if key == 'q':
                    get = 10 + position * get_delta
                    sent = 16 + position * (get_delta + dispatch_delta)
                else:
                    get = 40 + 2 * 'rsu'.index(key)
                    sent = get + 1
                event[-1] = origin + (get if action == 'get' else sent)
            events.sort(key=lambda row: row[-1])
    return raw, startup.extract(raw), dispatch.extract(raw)


class DispatchTests(unittest.TestCase):
    def test_earliest_boundaries_need_not_belong_to_one_request(self):
        raw, prior, rows = evidence()
        ab, ba = rows['7tiles'][:2]
        self.assertEqual(ab['ids'], [list('qqqr'), list('qqqq')])
        self.assertEqual(ba['ids'], [list('qqqq'), list('qqqr')])
        self.assertEqual(ab['delta'], [2, 2, 6, 10])
        self.assertEqual(ba['delta'], [3, -1, 4, 6])
        for label, relative in [('first', [0, 10, 16, 130]), ('second', [0, 12, 20, 140])]:
            self.assertEqual([stamp - ab[label][0] for stamp in ab[label]], relative)
        for pair, base in zip(rows['7tiles'], prior['7tiles']):
            self.assertEqual(sum(pair['delta'][:3]), base['delta'][0])
        result = verify(raw, prior, rows)
        self.assertEqual(result['verdict'], 'supported')
        self.assertFalse(result['loads']['224']['AB']['passed'])
        for order, first, second in [('AB', 25, 0), ('BA', 0, 25)]:
            stats = result['loads']['7tiles'][order]
            self.assertEqual(stats['cross_first'], first)
            self.assertEqual(stats['cross_second'], second)

    def test_half_in_either_order_is_not_enough(self):
        for order, other in [('AB', 'BA'), ('BA', 'AB')]:
            with self.subTest(order=order):
                result = verify(*evidence(**{order.lower(): [(2, 3, 5)] * 25}))
                self.assertEqual(result['verdict'], 'refuted')
                stats = result['loads']['7tiles']
                self.assertFalse(stats[order]['passed'])
                self.assertTrue(stats[other]['passed'])
                self.assertEqual(stats[order]['sums'], [50, 75, 125, 250])

    def test_nonpositive_total_refutes_even_when_final_interval_is_positive(self):
        for total in (0, -1):
            with self.subTest(total=total):
                result = verify(*evidence(ba=[(total - 1, 0, 1)] * 25))
                self.assertEqual(result['verdict'], 'refuted')
                self.assertFalse(result['loads']['7tiles']['BA']['passed'])

    def test_signed_aggregation_keeps_negative_and_tied_pairs(self):
        block = [(2, 2, 6), (1, 0, 9), (-1, -1, 0), (0, 0, 0), (-1, 1, 2)]
        result = verify(*evidence(ab=block * 5))
        self.assertEqual(result['verdict'], 'supported')
        stats = result['loads']['7tiles']['AB']
        self.assertEqual(stats['sums'], [5, 10, 85, 100])
        self.assertEqual(stats['medians'], [0, 0, 2, 2])
        self.assertEqual(len(stats['groups']), 5)
        for group, row in enumerate(stats['groups'], 1):
            self.assertEqual(row['group'], group)
            self.assertEqual(row['sums'], [1, 2, 17, 20])
            self.assertEqual(row['medians'], [0, 0, 2, 2])

    def test_edited_evidence_cannot_pass_by_preserving_totals(self):
        for field in ('prior', 'delta', 'ids', 'first', 'order', 'group', 'type'):
            with self.subTest(field=field):
                raw, prior, rows = evidence()
                row = rows['7tiles'][0]
                if field == 'prior':
                    prior['7tiles'][0]['delta'] = [11, -3, 8]
                elif field == 'delta':
                    row[field] = [3, 1, 6, 10]
                elif field == 'ids':
                    row[field][0][-1] = 'q'
                elif field == 'first':
                    row[field] = [stamp + 1 for stamp in row[field]]
                elif field == 'type':
                    row['delta'][0] = 2.0
                else:
                    row[field] = 'BA' if field == 'order' else 2
                self.assertEqual(verify(raw, prior, rows)['verdict'], 'undetermined')

    def test_original_events_outputs_and_counts_must_verify(self):
        for field in ('get', 'dispatch', 'active', 'outputs', 'calls'):
            with self.subTest(field=field):
                raw, prior, rows = evidence()
                arm = raw['loads']['7tiles'][1]['b']
                if field in ('get', 'dispatch'):
                    events = arm['events']
                    events[:] = [e for e in events if e[:3] != [field, 'image', 'q']]
                elif field == 'active':
                    del arm[field]
                elif field == 'outputs':
                    arm[field]['v'] = 'e' * 64
                else:
                    arm[field]['s'] = 6
                self.assertEqual(verify(raw, prior, rows)['verdict'], 'undetermined')

    def test_missing_reference_pairs_are_not_silently_dropped(self):
        raw, prior, rows = evidence()
        rows['224'].pop()
        self.assertEqual(verify(raw, prior, rows)['verdict'], 'undetermined')

    def test_inconsistent_archive_manifest_is_rejected(self):
        with TemporaryDirectory() as tmp, patch.object(startup, 'archive', return_value={}):
            folder = Path(tmp) / dispatch.SOURCE
            folder.mkdir()
            (folder / 'manifest.json').write_text('{}')
            with self.assertRaises(ValueError):
                dispatch.archive(Path(tmp))

    def test_report_carries_both_orders_and_all_groups(self):
        page = dispatch.report(verify(*evidence()))
        for shape in ('224', '7tiles'):
            for order in ('AB', 'BA'):
                self.assertEqual(page.count(f'|{shape}|{order}|'), 7)
        self.assertIn('25 / 0', page)
        self.assertIn('0 / 25', page)
        self.assertIn('60.00%', page)
