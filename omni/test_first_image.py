import unittest
from omni import first_image
from omni.first_image_check import verify
from omni.test_handoff import sample


def scenario(begin=85,dispatch=100,finish=205):
    raw,stages=sample(6,30)
    # Earlier completion comes from image 2. Image 3 starts first but finishes later.
    changed=[]
    for line in stages.splitlines():
        fields=line.split()
        key=fields[4]
        event=fields[6]
        if key.startswith('E'):
            delta={('2','preprocess_start'):begin,('2','preprocess_end'):finish,
                   ('1','stage_dispatch'):dispatch,('3','preprocess_start'):75}
            t=int(fields[0])
            fields[0]=str(t-t%1000+delta.get((key[-1],event),t%1000))
        changed.append(' '.join(fields))
    return raw,'\n'.join(changed)


class FirstImageTest(unittest.TestCase):
    def test_signed_changes_and_reference(self):
        raw,stages=scenario()
        doc=first_image.analyze(raw,stages)
        checked=verify(raw,stages,doc)
        self.assertEqual(checked['verdict'],'supported')
        self.assertEqual(checked['deltas']['E'],dict(t_ns=40,p_ns=80,s_ns=-40,share_pct=200))
        self.assertEqual(checked['groups']['E']['per_round_ns'][0],[120,15,105])
        self.assertIsNone(checked['deltas']['A']['share_pct'])

    def test_boundaries(self):
        for start,dispatch,finish,verdict,ratio in [
                (92,100,204,'refuted',50), (95,100,205,'refuted',0),
                (90,105,205,'no_increase',None), (90,110,205,'no_increase',None)]:
            raw,stages=scenario(start,dispatch,finish)
            checked=verify(raw,stages,first_image.analyze(raw,stages))
            self.assertEqual(checked['verdict'],verdict)
            self.assertEqual(checked['deltas']['E']['share_pct'],ratio)

    def test_ties_and_invalid_worker(self):
        raw,stages=scenario(75,100,206)
        doc=first_image.analyze(raw,stages)
        self.assertEqual(verify(raw,stages,doc)['groups']['E']['ties'],8)
        for raw,bad in [scenario(86,100,206),
                        (raw,stages.replace('1 2 E0_2 preprocessing preprocess_end',
                                            '1 5 E0_2 preprocessing preprocess_end')),
                        (raw,stages.replace('E0_2 preprocessing preprocess_end','E0_2 preprocessing missing'))]:
            with self.assertRaises(ValueError):
                first_image.analyze(raw,bad)
            self.assertIsNone(verify(raw,bad,{'verdict':'undetermined'}))

    def test_tampering_rejected(self):
        raw,stages=scenario()
        doc=first_image.analyze(raw,stages)
        doc['groups']['E']['rounds'][0]['duration_ns']+=1
        with self.assertRaises(ValueError):
            verify(raw,stages,doc)
        doc=first_image.analyze(raw,stages)
        doc['deltas']['E']['s_ns']*=-1
        with self.assertRaises(ValueError):
            verify(raw,stages,doc)
