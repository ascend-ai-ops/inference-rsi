"""Synthetic, offline SSE captures for adapter tests and integration examples."""
import hashlib
import json
import unittest
from pathlib import Path

from ops.adapters import convert
from ops.contract import evaluate


def _line(choices, usage=None):
    return 'data: ' + json.dumps(dict(id='synthetic', choices=choices, usage=usage))


def fixture():
    """Fresh AB/BA capture. Exercise both inline and trailing usage formats."""
    doc = json.loads(Path(__file__).with_name('example.json').read_text())
    doc['schema'] = 'ops-sse-v1'
    for pair in doc['pairs']:
        for arm in ('baseline', 'candidate'):
            for row in pair[arm]:
                first, end = row.pop('first_ns'), row.pop('end_ns')
                output = '回答 ' + row.pop('output')
                usage = dict(completion_tokens=row.pop('tokens'))
                final = dict(index=0, delta={}, finish_reason=row.pop('finish'))
                row['input'] = hashlib.sha256(row['input'].encode()).hexdigest()
                events = [[row['start_ns'] + 1, _line([dict(delta=dict(role='assistant', content=''))])]]
                chunks = [output] if arm == 'baseline' else [output[:2], output[2:]]
                for i, chunk in enumerate(chunks):
                    events.append([first + i, _line([dict(index=0, delta=dict(content=chunk))])])
                if arm == 'baseline':
                    events.append([end - 2, _line([final], usage)])
                else:
                    events.append([end - 2, _line([final])])
                    events.append([end - 1, _line([], usage)])
                events.append([end, 'data: [DONE]'])
                row['events'] = events
    return doc


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.doc = fixture()
        self.row = self.doc['pairs'][0]['baseline'][0]
        self.events = self.row['events']
        self.policy = json.loads(Path(__file__).with_name('example_slo.json').read_text())

    def test_end_to_end(self):
        original = json.dumps(self.doc)
        converted = convert(self.doc)
        self.assertEqual(json.dumps(self.doc), original)
        self.assertEqual(converted['nodes'], self.doc['nodes'])
        self.assertEqual(converted['service'], self.doc['service'])
        row = converted['pairs'][0]['baseline'][0]
        self.assertEqual(row, dict(id='a0', role='text', input=self.row['input'],
                         output=hashlib.sha256('回答 out1'.encode()).hexdigest(),
                         start_ns=0, first_ns=150000000, end_ns=162000000, tokens=2, finish='stop',
                         stream_timing=dict(text_chunks=1, max_gap_ns=None, done_tail_ns=12000000)))
        result = evaluate(converted, self.policy)
        self.assertEqual(result['state'], 'inspect')
        self.assertEqual((result['baseline']['passed'], result['candidate']['passed']), (1, 2))

    def test_redaction(self):
        for obj in (self.doc, self.doc['service'], self.doc['nodes'][0], self.doc['pairs'][0], self.row):
            obj['prompt'] = 'SECRET'
        self.events[1][1] = _line([dict(text='SECRET')])
        rendered = json.dumps(convert(self.doc), ensure_ascii=False)
        for value in ('SECRET', 'data:', '回答', 'out1', 'events'):
            self.assertNotIn(value, rendered)
        self.events[1][1] = 'data: {"error":"SECRET"}'
        with self.assertRaises(ValueError) as error:
            convert(self.doc)
        self.assertNotIn('SECRET', str(error.exception))

    def test_legacy_text_and_running_usage(self):
        self.doc.pop('nodes')
        self.events[0][1] = _line([dict(text='')], dict(completion_tokens=0))
        self.events[1][1] = _line([dict(text='回答')], dict(completion_tokens=1))
        self.events[2][1] = _line([dict(text=' out1', finish_reason='stop')], dict(completion_tokens=2))
        self.events[3][1] = 'data:[DONE]\r\n'
        converted = convert(self.doc)
        self.assertNotIn('nodes', converted)
        self.assertEqual(evaluate(converted, self.policy)['state'], 'inspect')

    def test_output_mismatch_preserved(self):
        self.events[1][1] = _line([dict(delta=dict(content='回答 out1 '))])
        self.assertEqual(evaluate(convert(self.doc), self.policy)['state'], 'output_mismatch')
        self.events[1][1] = _line([dict(delta=dict(content='回答 out1'))])
        self.events[2][1] = _line([dict(finish_reason='length')], dict(completion_tokens=2))
        self.assertEqual(evaluate(convert(self.doc), self.policy)['state'], 'output_mismatch')

    def test_missing_or_reordered_events(self):
        original = self.events
        for events in (original[:-1], original[:2] + original[3:], original[:1] + original[2:],
                       original + original[-1:], original[:3] + original[2:],
                       original[:2] + [[1, original[2][1]]] + original[3:],
                       [[False, original[0][1]]] + original[1:]):
            with self.subTest(count=len(events)), self.assertRaises(ValueError):
                self.row['events'] = events
                convert(self.doc)

    def test_reject_invalid_chunks(self):
        for line in ('bad line', 'data: {', 'data: {"choices":[],"choices":[]}',
                     'data: {"error":{"message":"overloaded"}}',
                     'data: {"id":"other","choices":[{"text":"x"}]}',
                     _line([dict(text='x'), dict(text='y')]), _line([dict(text='x', index=1)]),
                     _line([dict(delta=dict(content='x', error='timeout'))]),
                     _line([dict(delta=dict(content='x', tool_calls=[{}]))]),
                     _line([dict(delta=dict(reasoning_content='hidden', content='x'))]),
                     _line([dict(delta=dict(content='x', refusal='refused'))]),
                     _line([dict(text='x', finish_reason='error')])):
            with self.subTest(line=line), self.assertRaises(ValueError):
                self.events[1][1] = line
                convert(self.doc)

    def test_failure_or_single_token(self):
        self.row['error'] = 'timeout'
        with self.assertRaisesRegex(ValueError, 'failed request'):
            convert(self.doc)
        self.row.pop('error')
        self.events[2][1] = _line([dict(finish_reason='stop')], dict(completion_tokens=1))
        with self.assertRaisesRegex(ValueError, 'TPOT'):
            convert(self.doc)

    def test_final_usage_required(self):
        self.events[1][1] = _line([dict(text='x')], dict(completion_tokens=2))
        for usage in (None, {}, dict(completion_tokens=True), dict(completion_tokens=1),
                      dict(completion_tokens=2.5), dict(completion_tokens='2')):
            with self.subTest(usage=usage), self.assertRaises(ValueError):
                self.events[2][1] = _line([dict(finish_reason='stop')], usage)
                convert(self.doc)
        self.events[2][1] = _line([dict(finish_reason='stop')], dict(completion_tokens=2))
        self.events.insert(-1, [self.events[-1][0], _line([], dict(completion_tokens=3))])
        with self.assertRaises(ValueError):
            convert(self.doc)

    def test_invalid_digest(self):
        self.row['input'] = 'original prompt'
        with self.assertRaises(ValueError):
            convert(self.doc)
