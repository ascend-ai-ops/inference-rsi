from copy import deepcopy
import unittest

from omni.entry_binding import experiment, replay, anchored
from omni.entry_binding_check import verify


def recheck(r):
    return replay(r['events'],r['entries'],r['requests'],r['n'])


class EntryBindingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=experiment()

    def test_all_permutations_and_reuse(self):
        summary=verify(self.data)
        self.assertEqual(summary['verdict'],'supported')
        self.assertEqual(summary['normal_accepted'],2)
        self.assertEqual(summary['baseline_misses'],23)
        self.assertEqual(summary['permutation_rejected'],23)
        self.assertEqual(summary['rejected'],28)
        self.assertEqual(summary['interval_matches'],[24]*30)
        for i,r in enumerate(self.data['records']):
            self.assertEqual(r['anchored'],i in (0,29))
            self.assertEqual(r['baseline'],i!=24)
            self.assertEqual(recheck(r)['anchored'],r['anchored'])

    def test_no_oracle_input_and_insufficient_entries(self):
        rec=deepcopy(self.data['records'][0])
        del rec['truth'],rec['case']
        rec['entries'].reverse()
        self.assertTrue(recheck(rec)['anchored'])
        for field in ('pid','tid','n','wall'):
            with self.subTest(field=field):
                bad=deepcopy(rec)
                bad['entries'][0][field]=-1
                self.assertFalse(recheck(bad)['anchored'])
        entries=rec['entries']
        for subset in ([],entries[1:],entries[1:]+[entries[1]]):
            self.assertFalse(anchored(rec['events'],subset,rec['requests'],rec['n']))

    def test_common_failure_requires_external_evidence(self):
        data=deepcopy(self.data)
        record=data['records'][1]
        # Swap both independent inputs in concert. Internal consistency cannot
        # resolve this common failure. The separate driver still detects it.
        ids=record['requests']
        swapped={ids[2]:ids[3],ids[3]:ids[2]}
        for entry in record['entries']:
            entry['rid']=swapped.get(entry['rid'],entry['rid'])
        self.assertTrue(recheck(record)['anchored'])
        with self.assertRaises(ValueError):
            verify(data)
        self.assertEqual(verify(dict(self.data,source='context',verdict='unproven'))['verdict'],'unproven')

    def test_refutation_and_tampering(self):
        for index in (0,2,24,26,29):
            doc=deepcopy(self.data)
            row=doc['records'][index]
            row['anchored']=not row['anchored']
            with self.assertRaises(ValueError):
                verify(doc)
            doc['verdict']='refuted'
            self.assertEqual(verify(doc)['failures'],[row['case']])
        doc=deepcopy(self.data)
        doc['records'][21]['truth'][0]['outer_start']['tid']=-1
        with self.assertRaises(ValueError):
            verify(doc)
