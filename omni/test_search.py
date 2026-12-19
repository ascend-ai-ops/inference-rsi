"""Offline gate tests. No accelerator, Pillow or PyTorch required."""
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest

if __package__:
    from . import local_search as search
    from . import test_candidate
else:
    import local_search as search
    import test_candidate


def pairs(value=94):
    return [dict(order='AB' if i%2==0 else 'BA',a=100,b=value) for i in range(search.ROUNDS)]


class SearchTests(unittest.TestCase):
    def test_structure(self):
        self.assertFalse(test_candidate.structural()['device_checked'])

    def test_single_blob_reference(self):
        values = bytes([255,0,127,255,128])
        expected = struct.pack('=5f',1,-1,-0.003921568393707275,1,0.003921627998352051)
        self.assertEqual(expected,search.reference(values,search.lookup_table()))

    def test_rejects_malformed_and_incomplete(self):
        for data in (pairs()[:-1],pairs(float('nan')),pairs(0)):
            with self.assertRaises(ValueError):
                search.assess(data)
        data = pairs()
        data[1]['order']='AB'
        with self.assertRaises(ValueError):
            search.assess(data)
        self.assertFalse(search.passes({'224':search.assess(pairs())}))

    def test_stability(self):
        self.assertFalse(search.assess(pairs())['rejection'])
        self.assertTrue(search.assess(pairs(104))['rejection'])
        unstable = pairs()
        for i,row in enumerate(unstable):
            row['b'] = 76 if i%2 else 99
        self.assertTrue(search.assess(unstable)['rejection'])
        sporadic = pairs()
        sporadic[3]['b'] = 500
        self.assertTrue(search.assess(sporadic)['rejection'])

    def test_nomination(self):
        steady = {k:search.assess(pairs(96)) for k in search.LOADS}
        fast = {k:search.assess(pairs(80)) for k in search.LOADS}
        fast['224'] = search.assess(pairs(101))
        self.assertEqual(search.nominate(dict(fast=fast, steady=steady)), 'steady')

    @unittest.skipUnless(any(shutil.which(c) for c in ['cc','gcc','clang']), 'requires C11')
    def test_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            result = search.run(path)
            self.assertEqual(result['reference'],'baseline')
            self.assertEqual(list(result['holdout']),[result['nominee']])
            self.assertEqual(len(result['tests']),16)
            self.assertTrue((path/'lookup.c').read_text().startswith(search.BASE))
            for file,digest in result['files'].items():
                self.assertEqual(search.sha((path/file).read_bytes()),digest)
            self.assertEqual((path/'result.sha256').read_text().split()[0],
                             search.sha((path/'result.json').read_bytes()))
            first,second = (json.loads((path/f).read_text()) for f in ['search.json','holdout.json'])
            self.assertEqual(first['nominee'],second['nominee'])
            for k in search.LOADS:
                self.assertNotEqual(first['raw'][k]['tiles'][0]['input_sha256'],
                                    second['raw'][k]['tiles'][0]['input_sha256'])
                self.assertEqual(len(first['raw'][k]['pairs'][result['nominee']]),search.ROUNDS)
            with self.assertRaises(FileExistsError):
                search.run(path)
