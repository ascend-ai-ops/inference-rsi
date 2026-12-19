"""Synthetic scoring tests independent of the routing implementation and source corpus."""
import unittest

from omni.text_route_check import verify


def examples():
    refs = ['mixed', 'text', 'image', 'text', 'invalid', 'audio', 'video',
            'inline', 'audio_bytes', 'tokens', 'tts', 'text']
    rows = [dict(case=i, reference=ref, lane='ordinary', ambiguous=False)
            for i, ref in enumerate(refs, 1)]
    rows[1]['lane'] = 'text'
    rows[-1]['ambiguous'] = True
    return rows


def numbered(rows):
    return [dict(row, case=i) for i, row in enumerate(rows, 1)]


class TextRouteScoreTests(unittest.TestCase):
    def test_partial_text_coverage_and_reordering(self):
        rows = examples()
        stats = verify(rows)
        self.assertEqual(stats['verdict'], 'supported')
        self.assertEqual(stats['count'], 12)
        self.assertEqual(stats['by_reference']['text'], 3)
        self.assertEqual((stats['eligible'], stats['accepted']), (2, 1))
        self.assertEqual(stats['rejected_text'], [4])
        self.assertEqual(stats['violations'], [])
        reverse = verify(numbered(reversed(rows)))
        self.assertEqual(reverse['verdict'], 'supported')
        self.assertEqual(reverse['rejected_text'], [9])

    def test_each_unsafe_acceptance_and_all_rejections(self):
        for row in examples():
            if row['reference'] != 'text' or row['ambiguous']:
                with self.subTest(row=row):
                    rows = examples()
                    rows[row['case'] - 1]['lane'] = 'text'
                    stats = verify(rows)
                    self.assertEqual(stats['verdict'], 'refuted')
                    self.assertEqual(stats['violations'], [row['case']])
        rows = examples()
        rows[1]['lane'] = 'ordinary'
        stats = verify(rows)
        self.assertEqual(stats['verdict'], 'refuted')
        self.assertEqual(stats['rejected_text'], [2, 4])

    def test_missing_categories_or_ambiguity(self):
        for ref in {r['reference'] for r in examples()}:
            with self.subTest(ref=ref):
                rows = numbered(r for r in examples() if r['reference'] != ref)
                expected = 'supported' if ref in ('tts', 'tokens') else 'undetermined'
                self.assertEqual(verify(rows)['verdict'], expected)
        self.assertEqual(verify(examples()[:-1])['verdict'], 'undetermined')
        self.assertEqual(verify([])['verdict'], 'undetermined')
        rows = numbered(r for r in examples() if r['reference'] != 'text' or r['ambiguous'])
        self.assertEqual(verify(rows)['verdict'], 'undetermined')

    def test_invalid_evidence(self):
        for key, value in [('case', True), ('case', 2), ('lane', 'unknown'),
                           ('reference', 'other'), ('ambiguous', 0)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                rows = examples()
                rows[0][key] = value
                verify(rows)
        with self.assertRaises(ValueError):
            verify([{}])


class Candidate(unittest.TestCase):
    def test_scheduler_inputs(self):
        from types import SimpleNamespace
        from omni.text_route import text_only
        data=[dict(role='user',content='plain')]
        obj=SimpleNamespace(inputs=data,metadata={},params={'stream':True,'stop':[],'stop_token_ids':[]})
        self.assertTrue(text_only(obj))
        for key in ('images','videos','audio','audio_bytes','audios','video','unknown'):
            obj.inputs={'messages':data,key:None}
            self.assertFalse(text_only(obj))
        obj.inputs=data
        obj.params['stage_params']={}
        self.assertFalse(text_only(obj))

    def test_missing_messages_use_actual_template_input(self):
        import asyncio
        from pathlib import Path
        from unittest.mock import patch
        from omni import text_route
        root=Path(__file__).resolve().parents[1]
        if not text_route.location(root).is_dir():
            self.skipTest('no local source checkout')
        with patch.object(text_route,'corpus',return_value=[({},{},{}),({'messages':None},{},{})]):
            rows=asyncio.run(text_route.replay(root))['rows']
        self.assertEqual(rows[0],dict(case=1,reference='text',lane='ordinary',ambiguous=True))
        self.assertEqual(rows[1],dict(case=2,reference='invalid',lane='ordinary',ambiguous=False))
