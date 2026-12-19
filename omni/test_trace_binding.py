import copy
import unittest

from omni.trace_binding import accept, experiment, Trace
from omni.trace_binding_check import verify


class TraceBindingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=experiment()

    def test_control_and_outcomes(self):
        check=verify(self.data)
        self.assertEqual(check['verdict'],'supported')
        self.assertEqual(check['rejected'],8)
        self.assertEqual(check['interval_matches'],[24]*10)
        for key,record in self.data['records'].items():
            self.assertTrue(record['clean'])
            ids=[x['rid'] for x in record['truth']]
            self.assertEqual(accept(record['events'],ids),key.startswith('clean_'))

    def test_false_accept_or_reject(self):
        for case in self.data['records']:
            doc=copy.deepcopy(self.data)
            row=doc['records'][case]
            row['accepted']=not row['accepted']
            with self.assertRaises(ValueError):
                verify(doc)
            doc['verdict']='refuted'
            self.assertEqual(verify(doc)['failures'],[case])

    def test_independent_truth_and_clock_checks(self):
        doc=copy.deepcopy(self.data)
        row=doc['records']['clean_first']
        # A complete exchange of both stage and call labels looks internally
        # consistent. Only the independent synthetic input oracle can expose it.
        swap={'clean_first-0':'clean_first-1','clean_first-1':'clean_first-0'}
        for e in row['events']:
            e['rid']=swap.get(e['rid'],e['rid'])
        with self.assertRaises(ValueError):
            verify(doc)
        for key in ('pid','tid','wall','cpu'):
            with self.subTest(key=key):
                row=copy.deepcopy(self.data['records']['clean_reuse'])
                next(e for e in row['events'] if e['phase']=='call_end')[key]=-1
                self.assertFalse(accept(row['events'],[r['rid'] for r in row['truth']]))

    def test_error_context_restoration(self):
        log=[]
        trace=Trace(log.append)
        with trace.stage('outer'):
            with self.assertRaisesRegex(RuntimeError,'test'):
                with trace.stage('inner'):
                    raise RuntimeError('test')
            self.assertEqual(trace.current.get(),'outer')
        self.assertIsNone(trace.current.get())
        self.assertEqual([r['ok'] for r in log],[True,True,False,True])

    def test_missing_or_bad_control(self):
        for key in ('truth','intervals','events'):
            doc=copy.deepcopy(self.data)
            del doc['records']['clean_first'][key]
            with self.assertRaises(ValueError):
                verify(doc)
        doc=copy.deepcopy(self.data)
        doc['records']['clean_reuse']['interval_matches']=1
        with self.assertRaises(ValueError):
            verify(doc)
