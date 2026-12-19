import unittest

from omni.test_image_call import sample, encode
from omni.thread_clock import analyze, render
from omni.thread_clock_check import verify


def fixture(cpu_delta=3,wall_delta=10):
    waves,log=sample()
    points=[]
    for line in log.splitlines():
        p=line.split()
        label,round_id,slot=p[4].split('_')
        if int(slot)>=2:
            base=(int(round_id)+1)*3000+'NAE'.index(label)*500+1
            elapsed=0
            if p[6]=='preprocess_end':
                elapsed=50
                if label=='E':
                    elapsed+=cpu_delta
                    p[0]=str(int(p[0])+wall_delta-10)
            p[1]=str(base+elapsed)
        points.append(' '.join(p))
    return encode(waves),'\n'.join(points)


def change(log,key,column,delta):
    lines=[]
    for line in log.splitlines():
        if key in line:
            parts=line.split()
            parts[column]=str(int(parts[column])+delta)
            line=' '.join(parts)
        lines.append(line)
    return '\n'.join(lines)


class ClockTest(unittest.TestCase):
    def test_sign_equality_and_missing_premise(self):
        for c,w,expected in [(3,10,'supported'),(5,10,'refuted'),(8,10,'refuted'),
                             (-2,0,'no_increase'),(-1,-1,'no_increase'),(-2,10,'supported')]:
            raw,log=fixture(c,w)
            doc=analyze(raw,log)
            result=verify(raw,log,doc)
            self.assertEqual(result['verdict'],expected)
            self.assertEqual(result['change_ns']['E'],[32*w,32*c,32*(w-c)])
            self.assertEqual(len(result['no_increase']),8 if w<=0 else 0)
            self.assertEqual(len(result['counterexamples']),8 if expected=='refuted' else 0)

    def test_counterexample_kept_despite_group_support(self):
        raw,log=fixture()
        for slot in range(2,6):
            log=change(log,f'E_3_{slot} preprocessing preprocess_end',1,4)
        doc=analyze(raw,log)
        result=verify(raw,log,doc)
        self.assertEqual(result['verdict'],'supported')
        self.assertEqual(result['counterexamples'],[4])
        self.assertEqual(render(dict(doc,decision='',next='')).count('|反例|'),1)

    def test_bad_clock_and_identity(self):
        raw,log=fixture()
        end='A_0_2 preprocessing preprocess_end'
        for mutated in [change(log,end,1,100),change(log,end,1,-51),change(log,end,1,-50),
                        change(log,end,2,1),change(log,end,3,9),
                        change(log,'A_0_2 preprocessing',1,-490),
                        log.replace('A_0_2 preprocessing preprocess_end','A_0_2 preprocessing missing'),
                        '\n'.join(' '.join(line.split()[:1]+line.split()[2:]) if end in line else line
                                  for line in log.splitlines())]:
            with self.assertRaises((ValueError,KeyError)):
                analyze(raw,mutated)
            self.assertIsNone(verify(raw,mutated,dict(verdict='undetermined')))

    def test_tamper(self):
        raw,log=fixture()
        doc=analyze(raw,log)
        with self.assertRaises(ValueError):
            verify(raw,log,dict(doc,verdict='refuted'))
        doc['samples']['A'][0][1][1]+=1
        with self.assertRaises(ValueError):
            verify(raw,log,doc)
