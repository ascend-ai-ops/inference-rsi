import json
import unittest

from omni.handoff import analyze
from omni.handoff_check import verify


def sample(delay=6,gap=10):
    waves=[]
    stamps=[]
    for label in 'NAE':
        for i in range(8):
            start=1_000_000_000_000_000_000+i*1000
            rows=[dict(rid=f'{label}{i}_{j}',start=start,end=start+500) for j in range(6)]
            waves.append(dict(n=i,tag=label,rows=rows))
            def emit(j,phase,dt,tid):
                stamps.append(f"{start+dt} 0 1 {tid} {rows[j]['rid']} preprocessing {phase}")
            emit(1,'stage_dispatch',100,1)
            emit(1,'preprocess_start',200+gap,3)
            for j,lag in enumerate([0,delay,20,30],2):
                emit(j,'preprocess_start',90,j)
                emit(j,'preprocess_end',200+lag,j)
    return '\n'.join(map(json.dumps,waves)), '\n'.join(stamps)


class HandoffTest(unittest.TestCase):
    def evaluate(self,raw,stages):
        doc=analyze(raw,stages)
        groups,verdict=verify(raw,stages,doc)
        self.assertEqual(verdict,doc['verdict'])
        return groups,verdict

    def test_original_dispatch_and_ties(self):
        for lag,expected in [(6,'supported'),(5,'refuted'),(0,'refuted')]:
            groups,v=self.evaluate(*sample(lag))
            self.assertEqual(v,expected)
            g=groups['E']
            self.assertEqual((g['wait_ns'],g['first_ns'],g['q_ns']),(880,800,80))
            self.assertEqual((g['h_ns'],g['residual_ns']),(8*lag,80-8*lag))
            self.assertEqual(g['earliest'],8 if lag==0 else 0)

    def test_zero_denominator(self):
        groups,v=self.evaluate(*sample(0,0))
        self.assertEqual(v,'undetermined')
        self.assertFalse(groups['N']['valid'])

    def test_invalid_wave_does_not_mask_counterexample(self):
        for lag,expected in [(6,'undetermined'),(5,'refuted')]:
            raw,stages=sample(lag)
            for mutated in [stages.replace('1 3 A0_3 preprocessing preprocess_end','1 7 A0_3 preprocessing preprocess_end'),
                            stages.replace('1 3 A0_1 preprocessing preprocess_start','2 3 A0_1 preprocessing preprocess_start'),
                            stages.replace('1 3 A0_3','1 2 A0_3'),
                            stages.replace('A0_1 preprocessing stage_dispatch','A0_1 preprocessing unknown'),
                            stages+'\n'+stages.splitlines()[80]]:
                groups,v=self.evaluate(raw,mutated)
                self.assertEqual(v,expected)
                self.assertFalse(groups['A']['valid'])
            _,v=self.evaluate('\n'.join(raw.splitlines()[1:]),stages)
            self.assertEqual(v,expected)

    def test_invalid_time_and_tampering(self):
        _,v=self.evaluate(*sample(11,10))
        self.assertEqual(v,'undetermined')
        raw,stages=sample()
        doc=analyze(raw,stages)
        doc['groups']['N']['rounds'][1]['h_ns']+=1
        with self.assertRaises(ValueError):
            verify(raw,stages,doc)
        doc=analyze(raw,stages)
        doc['verdict']='refuted'
        with self.assertRaises(ValueError):
            verify(raw,stages,doc)
