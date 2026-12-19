import unittest
from omni.jitter import pair,J,replay

class JitterTest(unittest.TestCase):
    def test_clipping(self):
        for d in (-2*J,-J,-J+1,-1,0,1,J-1,J,2*J):
            x=pair(d)
            self.assertEqual(sum(x['jitter'])-sum(x['control']),max(0,J-abs(d)))
        self.assertEqual(pair(-J)['jitter'],[0,0])
        self.assertEqual(pair(J)['jitter'],[2*J,0])

    def test_missing(self):
        with self.assertRaisesRegex(ValueError,'eight'):
            replay('','')
