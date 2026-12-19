from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import council
import cycle


class RevisionScope(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.note = self.home / 'revision.txt'
        self.current = self.home / 'current.json'
        self.data = dict(priority={'cpu': 4, 'arrival': 1, 'slow': -3}, events=[])
        for name, value in [('HOME', self.home), ('audit', None), ('ask', None)]:
            mock = patch.object(council, name, value) if value else patch.object(council, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.audit.return_value = None

    def test_research_and_review_share_revision(self):
        note = 'topic=arrival\n复核原始图文混跑中的线程交接。'
        self.note.write_text(note)
        self.ask.side_effect = [dict(role='research', reported='mock', answer=dict(topic='arrival')),
                                dict(role='review', reported='mock', answer=dict(verdict='revise'))]
        council.run(self.data)
        research, review = [call.args for call in self.ask.call_args_list]
        self.assertEqual(research[2]['topic'], 'arrival')
        for role, instruction, payload in (research, review):
            self.assertEqual(payload['revision'], note)
            self.assertIn('revision', instruction)
        self.assertIn('必须判 revise', review[1])
        self.assertEqual(cycle.read(self.current)['verdict'], 'revise')
        self.assertEqual(council.shortlist(self.data), ['cpu', 'arrival'])

    def test_ineligible_topic_replaces_stale_approval_without_fallback(self):
        for name in ('slow', 'unknown', '', 'arrival'):
            with self.subTest(topic=name):
                self.audit.return_value = dict(topic='arrival', verdict='revise')
                self.note.write_text('topic='+name+'\n修订问题')
                cycle.write(self.current, dict(id='old', topic='cpu', verdict='test'))
                council.run(self.data)
                state = cycle.read(self.current)
                self.assertEqual((state['topic'], state['verdict']), (name, 'revise'))
                self.assertNotIn('id', state)
                self.assertTrue(state['reason'])
                self.ask.assert_not_called()
