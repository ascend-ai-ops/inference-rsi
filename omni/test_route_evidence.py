"""Only typed, bounded examples may enter a model review."""
import unittest
from omni.route_evidence import EXPECTED, PIN, shape, signature


class AuditEvidence(unittest.TestCase):
    def test_preexisting_pin(self):
        self.assertEqual(signature(EXPECTED),PIN)
        self.assertNotEqual(signature(tuple(reversed(EXPECTED))),PIN)
        with self.assertRaises(ValueError):
            signature(EXPECTED[:-1])

    def test_redact_values(self):
        value=[{'role':'user','content':[{'type':'image_url','image_url':{'url':'private'}}]}]
        view=shape(value)
        self.assertEqual(view[0]['content'][0],{'type':'image_url','image_url':{'url':'str'}})
        self.assertEqual(shape({'type':'private','audio_bytes':b'private'}),{'type':'str','audio_bytes':'bytes'})
        self.assertNotIn('private',str(view))
        with self.assertRaises(ValueError):
            shape({'arbitrary-key':'private'})

    def test_presence(self):
        self.assertNotEqual(shape({}),shape({'messages':None}))
        self.assertNotEqual(shape(' '),shape('content'))
