import json
import unittest
from itertools import permutations, product

from omni.call_bounds import analyze, possibilities, render
from omni.call_bounds_check import verify, match
from omni.test_thread_clock import fixture
from omni.test_image_call import encode


def example(extend):
    raw,log=fixture(cpu_delta=-30)
    waves=list(map(json.loads,raw.splitlines()))
    for wave in waves:
        if wave['tag']=='E':
            for e in wave['events']:
                e['end']+=extend
    return waves,log


class BoundsTest(unittest.TestCase):
    def test_bruteforce_integer_allocations(self):
        windows=[(1,7,5),(2,7,2),(0,5,3),(3,8,1)]
        calls=[(3,6),(2,4),(3,5),(1,5)]
        expected=[]
        for order in permutations(calls):
            feasible=[]
            for (s,t,cpu),(a,b) in zip(windows,order):
                feasible.append([b-a-x for x in range(cpu+1)
                                 if s<=a<b<=t and x<=b-a and cpu-x<=t-s-(b-a)])
            sums=[sum(x) for x in product(*feasible)]
            if sums:
                expected.append([min(sums),max(sums)])
        self.assertGreater(len(set(map(tuple,expected))),1)
        self.assertEqual(possibilities(windows,calls),sorted(expected))
        slots=[(a,b,b-a-t) for a,b,t in windows]
        self.assertEqual(match(slots,[dict(start=a,end=b) for a,b in calls]),sorted(expected))

    def test_tight_bound_and_zero(self):
        for extra in (11,12,30):
            waves,log=example(extra)
            raw=encode(waves)
            doc=analyze(raw,log)
            summary=verify(raw,log,doc)
            self.assertEqual(summary['delta_bounds_ns']['E'][0],32*(extra-12))
            self.assertEqual(summary['verdict'],'supported' if extra>12 else 'refuted')
            self.assertEqual(summary['nonpositive_possible_rounds'],[] if extra>12 else list(range(1,9)))
            self.assertEqual(len(doc['options']['N'][0]),24)
            for wave in waves:
                wave['events'].reverse()
            self.assertEqual(analyze(encode(waves),log),doc)
            self.assertIn('同一工作线程',render(dict(doc,decision='',limits='',next='')))

    def test_missing_match_and_tamper(self):
        waves,log=example(30)
        raw=encode(waves)
        doc=analyze(raw,log)
        doc['options']['A'][0].pop()
        with self.assertRaises(ValueError):
            verify(raw,log,doc)
        for call in waves[-1]['events'][:2]:
            call['end']=waves[-1]['rows'][0]['start']+215
        raw=encode(waves)
        with self.assertRaises(ValueError):
            analyze(raw,log)
        self.assertIsNone(verify(raw,log,dict(verdict='undetermined')))

    def test_previous_exceptions_stay_separate(self):
        raw,log=fixture(cpu_delta=6)
        doc=analyze(raw,log)
        self.assertEqual(verify(raw,log,doc)['prior_stage_exceptions'],list(range(1,9)))
        doc['stage_exceptions']=[]
        with self.assertRaises(ValueError):
            verify(raw,log,doc)
