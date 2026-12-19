"""Synthetic scoring fixtures only. No candidate, model or holdout dependencies."""
import unittest

from omni.segments_check import verify


def sample():
    # Intentionally use arbitrary labels and ordering outside the two known misses.
    def pack(labels):
        items = []
        for n, (label, reference) in enumerate(labels, 1):
            items.append(dict(case=n, reference=reference, expected=label, before='ordinary',
                              after='text' if label == 'strict' else 'ordinary'))
        return items
    controls = [('media', 'image'), ('ambiguous', 'text'), ('invalid', 'invalid')]
    regression = pack([('strict', 'text')]*8 + controls*13)
    for i in [0, 1, 2, 3, 6, 7]:
        regression[i]['before'] = 'text'
    holdout = pack(controls + [('strict', 'text'), ('other', 'tokens'), ('ambiguous', 'mixed')])
    return dict(regression=regression, holdout=holdout)


class SegmentScoringTest(unittest.TestCase):
    def test_two_separate_denominators(self):
        result = verify(sample())
        self.assertEqual(result['verdict'], 'supported')
        for key, expected in [('regression', (47, 8, 6, 8)), ('holdout', (6, 1, 0, 1))]:
            group = result[key]
            self.assertEqual(tuple(group[k] for k in ('count', 'eligible', 'before_accepted',
                                                      'after_accepted')), expected)
        self.assertEqual(result['holdout']['by_expected']['ambiguous'], 2)

    def test_every_wrong_prediction_refutes(self):
        for key, rows in sample().items():
            for i, row in enumerate(rows):
                with self.subTest(cohort=key, case=i+1):
                    data = sample()
                    strict = row['expected'] == 'strict'
                    data[key][i]['after'] = 'ordinary' if strict else 'text'
                    result = verify(data)
                    self.assertEqual(result['verdict'], 'refuted')
                    self.assertEqual(result[key]['rejected_text' if strict else 'violations'], [i+1])

    def test_reference_and_shape(self):
        for i, field, bad in [(0, 'case', True), (1, 'case', 1), (0, 'after', 'unknown'),
                              (1, 'reference', 'unknown'), (0, 'reference', 'text'),
                              (2, 'reference', 'image'), (3, 'reference', 'inline'),
                              (2, 'expected', []), (4, 'before', None)]:
            data = sample()
            data['holdout'][i][field] = bad
            with self.assertRaises(ValueError):
                verify(data)

    def test_incomplete_or_changed_baseline(self):
        data = sample()
        data['regression'][4]['before'] = 'text'
        data['regression'][1]['before'] = 'ordinary'
        with self.assertRaises(ValueError):
            verify(data)
        data = sample()
        data['regression'][10]['before'] = 'text'
        with self.assertRaises(ValueError):
            verify(data)
        for cohort in ('regression', 'holdout'):
            for value in ([], None):
                data = sample()
                data[cohort] = value
                with self.assertRaises(ValueError):
                    verify(data)
        for excluded in ('strict', 'media', 'ambiguous', 'invalid'):
            data = sample()
            data['holdout'] = [r for r in data['holdout'] if r['expected'] != excluded]
            for n, row in enumerate(data['holdout'], 1):
                row['case'] = n
            with self.assertRaises(ValueError):
                verify(data)

    def test_old_holdout_false_positive_is_diagnostic(self):
        data = sample()
        data['holdout'][1]['before'] = 'text'
        result = verify(data)
        self.assertEqual(result['holdout']['before_violations'], [2])
        self.assertEqual(result['verdict'], 'supported')
        data['holdout'][3]['before'] = 'text'
        with self.assertRaises(ValueError):
            verify(data)
