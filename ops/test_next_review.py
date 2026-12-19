import unittest

from .next_review import propose


def receipt(*reasons):
    review = dict(schema='ops-decision-v1', auto_promote=False, reasons=list(reasons),
                  state='hold' if reasons else 'manual_review',
                  scenarios={'mixed': dict(input_unmatched=0, workload='private-label')})
    return dict(schema='ops-review-v1', source='synthetic', auto_promote=False, review=review)


class ReviewTests(unittest.TestCase):
    def test_decision_paths(self):
        cases = {
            'policy': ['invalid_required_scenarios', 'invalid_policy'],
            'evidence': ['no_evidence', 'invalid_evidence:0', 'missing_scenario:mixed',
                         'duplicate_scenario:new', 'new:insufficient', 'mixed:warning:unbalanced_order'],
            'identity': ['service_mismatch:replay:device'],
            'input': ['text:unmatched'],
            'output': ['new:output_mismatch'],
            'capacity': ['invalid_inventory:new', 'no_capacity:mixed', 'no_common_node'],
            'slo': ['mixed:slo:short:2/4'],
            'regression': ['mixed:retest', 'mixed:warning:short.mean_ms.tpot', 'text:warning:slo_requests_s'],
        }
        for topic, reasons in cases.items():
            for reason in reasons:
                with self.subTest(reason=reason):
                    self.assertEqual(propose(receipt(reason))['topic'], topic)

    def test_one_question_independent_of_reason_order(self):
        reasons = ['missing_scenario:new', 'service_mismatch:mixed:model', 'mixed:unmatched',
                   'mixed:output_mismatch', 'no_common_node', 'mixed:slo:short:0/4', 'mixed:retest']
        for i, topic in enumerate(('evidence', 'identity', 'input', 'output', 'capacity', 'slo', 'regression')):
            result = propose(receipt(*reasons[i:]))
            self.assertEqual(result['topic'], topic)
            self.assertEqual(propose(receipt(*reversed(reasons[i:]))), result)

    def test_hidden_input_mismatch_and_zero_pass_count(self):
        example = receipt('mixed:output_mismatch')
        example['review']['scenarios']['mixed']['input_unmatched'] = 1
        self.assertEqual(propose(example)['topic'], 'input')
        self.assertEqual(propose(receipt('mixed:insufficient', 'mixed:slo:short:0/4'))['topic'], 'slo')
        self.assertEqual(propose(receipt('mixed:warning:unbalanced_order', 'mixed:slo:short:0/4'))['topic'],
                         'evidence')

    def test_holdout_and_sanitized_fields(self):
        positive = receipt()
        for source in ('synthetic', 'recorded'):
            result = propose(dict(positive, source=source))
            self.assertEqual(result['topic'], 'holdout')
            self.assertIn('留出', result['question'])
            self.assertIn('人工', result['stop'])
        negative = receipt('mixed:warning:private-label', 'mixed:retest')
        before = repr(negative)
        for case in (positive, negative):
            output = propose(case)
            self.assertEqual(set(output), {'topic', 'question', 'variable', 'stop', 'auto_promote'})
            self.assertIs(output['auto_promote'], False)
            self.assertNotIn('private-label', repr(output))
            self.assertTrue(all(output[k] for k in ('question', 'variable', 'stop')))
        self.assertEqual(repr(negative), before)

    def test_reject_inconsistent_receipts(self):
        valid = receipt()
        for invalid in (None, {}, dict(valid, schema='other'), dict(valid, auto_promote=True),
                        dict(valid, review=dict(valid['review'], auto_promote=0)),
                        dict(valid, review=dict(valid['review'], state='hold')),
                        dict(valid, review=dict(valid['review'], reasons=['no_evidence'])),
                        receipt('unknown-reason')):
            with self.assertRaises(ValueError):
                propose(invalid)
