import unittest

from omni.test_handoff import sample
from omni.wave_images import analyze, render
from omni.wave_images_check import verify


def shift(stages,slots):
    shifted=[]
    for line in stages.splitlines():
        p=line.split()
        if p[4].startswith('E') and p[4][-1] in slots and p[6]=='preprocess_start':
            p[0]=str(int(p[0])-10)
        shifted.append(' '.join(p))
    return '\n'.join(shifted)


class WaveImagesTest(unittest.TestCase):
    def evaluate(self,raw,stages):
        doc=analyze(raw,stages)
        return verify(raw,stages,doc)

    def test_whole_wave_and_first_only(self):
        raw,stages=sample()
        self.assertEqual(self.evaluate(raw,stages)['verdict'],'refuted')
        e=self.evaluate(raw,shift(stages,'2345'))
        self.assertEqual(e['verdict'],'supported')
        self.assertEqual(e['groups']['E']['nonpositive_vs_N_rounds'],dict(four=[],three=[]))
        self.assertEqual(e['groups']['A']['four_by_round_ns'],[496]*8)
        only=self.evaluate(raw,shift(stages,'2'))
        self.assertEqual(only['verdict'],'refuted')
        self.assertEqual(only['groups']['E']['nonpositive_vs_N_rounds']['three'],list(range(1,9)))

    def test_ties_exhaustive_with_different_starts(self):
        raw,stages=sample(delay=0)
        tied=shift(stages,'2')
        checked=self.evaluate(raw,tied)
        self.assertEqual(checked['verdict'],'refuted')
        self.assertEqual(checked['groups']['E']['choices'],2**8)
        self.assertEqual(checked['groups']['E']['three_by_round_ns'],[[380,390]]*8)
        self.assertEqual(self.evaluate(raw,shift(stages,'25'))['verdict'],'supported')
        doc=analyze(raw,tied)
        page=render(dict(doc,decision='review',next='retest'))
        self.assertEqual(page.count('|是|'),8)

    def test_missing_stamp_or_duplicate_request(self):
        raw,stages=sample()
        for rows,events in [(raw,stages.rsplit('\n',1)[0]),
                            (raw.replace('A1_0','A0_0'),stages),
                            (raw,stages.replace('1 3 N1_3 preprocessing preprocess_end',
                                                '1 9 N1_3 preprocessing preprocess_end')),
                            (raw,stages+'\n'+stages.splitlines()[2])]:
            with self.assertRaises((ValueError,KeyError)):
                analyze(rows,events)
            self.assertIsNone(verify(rows,events,dict(verdict='undetermined')))

    def test_tamper(self):
        raw,stages=sample()
        doc=analyze(raw,stages)
        with self.assertRaises(ValueError):
            verify(raw,stages,dict(doc,verdict='supported'))
        doc['groups']['N']['rounds'][2]['durations_ns'][0]+=1
        with self.assertRaises(ValueError):
            verify(raw,stages,doc)
