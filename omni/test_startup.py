"""Synthetic event replay for the signed image-startup decomposition."""
import unittest

from omni.startup import extract
from omni.startup_check import verify
from omni.test_position import corpus


def archive(ab=None, ba=None):
    # Each value is (pre-start difference, total difference) in ns.
    cases = {'AB': [(21, 40)] * 19 + [(0, 0)] * 6 if ab is None else ab,
             'BA': [(11, 20)] * 25 if ba is None else ba}
    raw = corpus(ab=[total for _, total in cases['AB']],
                 ba=[total for _, total in cases['BA']])
    for index, pair in enumerate(raw['loads']['7tiles']):
        pre, _ = cases[pair['order']][index // 2]
        for position, label in enumerate(pair['order'].lower()):
            events = pair[label]['events']
            origin = events[0][-1]
            # Text starts at 105 or 125 ns. The second image starts before
            # the first one. Both the first and fifth image starts are fixed.
            starts = dict(q=180, r=130 + position * pre, s=181, u=182)
            for event in events:
                if event[0] == 'start' and event[2] in starts:
                    event[-1] = origin + starts[event[2]]
            events.sort(key=lambda event: event[-1])
    return raw


class StartupTests(unittest.TestCase):
    def test_boundaries_use_earliest_image_and_latest_image_publication(self):
        raw = archive()
        rows = extract(raw)
        for i, expected in enumerate(([21, 19, 40], [11, 9, 20])):
            row = rows['7tiles'][i]
            self.assertEqual(row['delta'], expected)
            first, second = row['first'], row['second']
            self.assertEqual(first[1] - first[0], 130)
            self.assertEqual(first[2] - first[0], 600)
            self.assertEqual(second[1] - second[0], 130 + expected[0])
            self.assertEqual(second[2] - second[0], 600 + expected[2])
        result = verify(raw, rows)
        self.assertEqual(result['verdict'], 'supported')
        self.assertFalse(result['loads']['224']['AB']['passed'])
        ab, ba = (result['loads']['7tiles'][order] for order in ('AB', 'BA'))
        self.assertEqual(ab['sums'], [399, 361, 760])
        self.assertEqual(ba['sums'], [275, 225, 500])
        self.assertEqual(ab['positive'], 19)
        self.assertEqual(ab['ties'], 6)
        self.assertEqual(ab['groups'][3]['sums'], [84, 76, 160])
        self.assertEqual(ab['groups'][4]['sums'], [0, 0, 0])

    def test_exactly_half_fails_even_if_other_order_passes(self):
        for order in ('AB', 'BA'):
            with self.subTest(order=order):
                cases = [(10, 20)] * 19 + [(0, 0)] * 6
                raw = archive(**{order.lower(): cases})
                result = verify(raw, extract(raw))
                self.assertEqual(result['verdict'], 'refuted')
                stats = result['loads']['7tiles']
                self.assertFalse(stats[order]['passed'])
                self.assertTrue(stats['BA' if order == 'AB' else 'AB']['passed'])

    def test_nonpositive_total_fails_even_with_positive_pre_start_difference(self):
        for total in (0, -2):
            with self.subTest(total=total):
                raw = archive(ba=[(3, total)] * 25)
                result = verify(raw, extract(raw))
                self.assertEqual(result['verdict'], 'refuted')
                self.assertFalse(result['loads']['7tiles']['BA']['passed'])

    def test_signed_samples_and_independent_column_medians(self):
        block = [(20, 10), (15, 30), (0, 0), (-2, -10), (1, -10)]
        raw = archive(ab=block * 5)
        result = verify(raw, extract(raw))
        self.assertEqual(result['verdict'], 'supported')
        stats = result['loads']['7tiles']['AB']
        self.assertEqual([stats[k] for k in ('positive', 'negative', 'ties')], [10, 10, 5])
        self.assertEqual(stats['sums'], [170, -70, 100])
        self.assertEqual(stats['medians'], [1, -8, 0])
        self.assertEqual(len(stats['groups']), 5)
        for number, group in enumerate(stats['groups'], 1):
            self.assertEqual(group['group'], number)
            self.assertEqual(group['sums'], [34, -14, 20])
            self.assertEqual(group['medians'], [1, -8, 0])

    def test_reject_edited_rows_even_if_additive_identity_still_holds(self):
        for field in ('delta', 'first', 'order', 'index'):
            with self.subTest(field=field):
                raw = archive()
                rows = extract(raw)
                row = rows['7tiles'][0]
                if field == 'delta':
                    row[field] = [22, 18, 40]
                elif field == 'first':
                    row[field] = [t + 1 for t in row[field]]
                else:
                    row[field] = 'BA' if field == 'order' else 2
                self.assertEqual(verify(raw, rows)['verdict'], 'undetermined')

    def test_incomplete_or_unverified_original_timing(self):
        for field in ('events', 'calls', 'outputs', 'inflight'):
            with self.subTest(field=field):
                raw = archive()
                rows = extract(raw)
                arm = raw['loads']['7tiles'][1]['b']
                if field == 'events':
                    arm[field][:] = [e for e in arm[field] if e[:3] != ['start', 'image', 'r']]
                elif field == 'inflight':
                    del arm[field]
                else:
                    del arm[field]['q']
                self.assertEqual(verify(raw, rows)['verdict'], 'undetermined')

    def test_incomplete_reference_load_is_not_dropped(self):
        raw = archive()
        rows = extract(raw)
        rows['224'].pop()
        self.assertEqual(verify(raw, rows)['verdict'], 'undetermined')

    def test_bad_original_output_or_call_count_invalidates_decomposition(self):
        for field, changed in [('outputs', 'a' * 64), ('calls', 6)]:
            with self.subTest(field=field):
                raw = archive()
                rows = extract(raw)
                raw['loads']['7tiles'][0]['a'][field]['q'] = changed
                self.assertEqual(verify(raw, rows)['verdict'], 'undetermined')


class StartupArchiveTests(unittest.TestCase):
    def test_manifest_cannot_be_substituted(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from omni import startup
        with TemporaryDirectory() as temp:
            root=Path(temp)
            (root/startup.SOURCE).mkdir()
            (root/startup.SOURCE/'manifest.json').write_text('{}')
            with self.assertRaises(ValueError):
                startup.archive(root)

    def test_negative_residual_is_not_clipped(self):
        from omni.startup import report
        raw=archive(ba=[(25,20)]*25)
        page=report(verify(raw,extract(raw)))
        self.assertIn('125.00%',page)
        self.assertIn('-0.000125',page)
