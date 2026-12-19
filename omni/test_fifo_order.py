import unittest

import feedback
from omni.fifo_order import simulate


def fixture():
    def group(pattern, waits):
        return dict(pattern_ns=[x*1000000 for x in pattern],
                    wait_ns=[x*1000000 for x in waits]*1000, p95_ns=max(waits)*1000000)
    return dict(initial_wait_ns=0, include_anchor=False, periods=1000,
                service_ns=8000000, quantile='nearest-rank', groups=dict(
                    alternating=group([4,16]*8, [4,0]*8),
                    clustered=group([4]*8+[16]*8, [4,8,12,16,20,24,28,32,24,16,8,0,0,0,0,0])))


class OrderTest(unittest.TestCase):
    def test_no_reset_and_nearest_rank(self):
        result=simulate([1,1],10,2)
        self.assertEqual(result['wait_ns'],list(range(1,21)))
        self.assertEqual(result['p95_ns'],19)
        self.assertEqual(simulate([2,3],2,2)['wait_ns'],[0]*4)

    def test_invalid_time(self):
        for args in [([],1,1), ([2.0],1,1), ([0],1,1), ([1],0,1), ([1],1,-1)]:
            with self.assertRaises(ValueError):
                simulate(*args)

    def test_diagnostic_only(self):
        doc=fixture()
        doc['reward']=999
        row=feedback.fifo_order(doc)
        self.assertEqual((row['reward'],row['punish'],row['evidence']),(0,0,1))
        self.assertEqual(row['delta_ns'],28000000)
        self.assertEqual(row['groups']['clustered']['histogram_ns']['32000000'],1000)

    def test_reject_wrong_controls_or_waves(self):
        for key in ('order','wait','anchor','rank','service','count'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                doc=fixture()
                g=doc['groups']['clustered']
                if key=='order': g['pattern_ns'].reverse()
                if key=='wait': g['wait_ns'][25]+=1
                if key=='anchor': doc['include_anchor']=True
                if key=='rank': g['p95_ns']=28000000
                if key=='service': doc['service_ns']=4000000
                if key=='count': g['wait_ns'].pop()
                feedback.fifo_order(doc)
