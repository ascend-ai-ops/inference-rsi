import json
import unittest
from omni.image_call import analyze, render
from omni.image_call_check import verify


def sample(extra=8):
    waves=[]
    log=[]
    for n in range(-1,8):
        for k in 'TNAE':
            t=10**18+len(waves)*1000
            rows=[]
            calls=[]
            for j in range(2 if k=='T' else 6):
                key=f'{k}_{n}_{j}'
                rows.append(dict(rid=key,start=t,end=t+500,kind='jpeg' if j>=2 else 'text'))
                def stamp(phase,offset):
                    thread=2 if j==1 else j
                    log.append(f'{t+offset} 0 1 {thread} {key} preprocessing {phase}')
                if j==1:
                    stamp('stage_dispatch',120)
                a=0 if j==0 else 240 if j==1 else 80
                b=40 if j==0 else 260 if j==1 else 200+j+(10 if k=='E' else 0)
                stamp('preprocess_start',a)
                stamp('preprocess_end',b)
                if j>=2:
                    calls.append(dict(mode='device_lut' if k=='E' else k,tiles=7,
                                      device='npu:0' if k=='E' else 'cpu',
                                      start=t+110+j,end=t+150+j+(extra if k=='E' else 0)))
            waves.append(dict(n=n,tag=k,rows=rows,events=calls[::-1]))
    return waves,'\n'.join(log)


def encode(waves):
    return '\n'.join(map(json.dumps,waves))


class CallTest(unittest.TestCase):
    def test_gain_and_equal_boundary(self):
        for extra,verdict in [(8,'supported'),(5,'refuted'),(0,'refuted')]:
            waves,log=sample(extra)
            raw=encode(waves)
            doc=analyze(raw,log)
            check=verify(raw,log,doc)
            self.assertEqual(check['verdict'],verdict)
            self.assertEqual(doc['rounds']['A'][0]['matches'],24)
            self.assertEqual(check['change_ns']['E'],[320,32*extra,320-32*extra])
            page=render(dict(doc,decision='test',next='test'))
            self.assertEqual(page.count('|是|'),len(check['counterexamples']))
            doc['totals']['N'][0]+=1
            with self.assertRaises(ValueError):
                verify(raw,log,doc)

    def test_missing_or_invalid_event(self):
        for change in [dict(mode='A'),dict(device='cpu'),dict(tiles=1),dict(end=12)]:
            waves,log=sample()
            waves[-1]['events'][0].update(change)
            self.invalid(waves,log)
        waves,log=sample()
        waves[-1]['events'].pop()
        self.invalid(waves,log)

    def test_insufficient_distinct_slots(self):
        waves,log=sample()
        e=waves[-1]
        for call in e['events'][:2]:
            call['end']=e['rows'][0]['start']+215
        self.invalid(waves,log)

    def invalid(self,waves,log):
        raw=encode(waves)
        with self.assertRaises(ValueError):
            analyze(raw,log)
        self.assertIsNone(verify(raw,log,dict(verdict='undetermined')))
