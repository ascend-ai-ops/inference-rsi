"""Counterexamples for the admission replay, with no live service or device."""
import unittest
from omni.split_admission_check import IMAGES, REQUESTS, verify
from omni.split_admission import report


def trace(split):
    image,text=('image','text') if split else ('all','all')
    events=[]
    def start(i):
        events.extend([['get',image,i],['dispatch',image,[i,'image']]])
    def release(i):
        events.extend([['release',image,i],['end',image,i],['out',image,i]])
    for key in IMAGES[:4]:
        events.append(['enq',image,key])
        start(key)
        events.append(['start',image,key])
    events.extend([['idle',text,'text'],['enq',image,'i4'],['enq',text,'t']])
    if not split:
        start('i4')
    pending=IMAGES[:4] if split else IMAGES[:]
    events.append(['wait',image,pending])
    output=[['get',text,'t'],['dispatch',text,['t','text']],['start',text,'t'],
            ['end',text,'t'],['out',text,'t']]
    if split:
        events.extend(output)
    events.append(['snapshot',image,dict(pending=pending,queued=['i4' if split else 't'],running=IMAGES[:4])])
    release('i0')
    events.append(['wake',image,None])
    if split:
        start('i4')
    else:
        events.extend(output)
    events.append(['start',image,'i4'])
    for key in IMAGES[1:]:
        release(key)
    limits={'image':4,'text':1} if split else {'all':5}
    return dict(limits=limits,pools={'image':4,'text':1},workers={'image':4,'text':1},
                drivers=len(limits),events=events,results=REQUESTS[:])


def fixture():
    return dict(cases=[trace(False),trace(True)])


class SplitTest(unittest.TestCase):
    def test_positive(self):
        doc=fixture()
        stats=verify(doc)
        self.assertEqual(stats['verdict'],'supported')
        self.assertEqual(stats['positive'],[True,True])
        self.assertEqual(stats['early'],[False,True])
        self.assertEqual(stats['drivers'],[1,2])
        self.assertEqual(stats['fifth_admitted'],[True,False])
        self.assertIn('snapshot',report({'trace':doc}))

    def test_start_is_not_result(self):
        doc=fixture()
        rows=doc['cases'][1]['events']
        rows.remove(['out','text','t'])
        rows.insert(rows.index(['start','image','i4']),['out','text','t'])
        self.assertEqual(verify(doc)['verdict'],'refuted')

    def test_missing_snapshot(self):
        doc=fixture()
        case=doc['cases'][0]
        case['events']=[r for r in case['events'] if r[0]!='snapshot']
        self.assertEqual(verify(doc)['verdict'],'undetermined')

    def test_budget_and_returned_ids(self):
        doc=fixture()
        doc['cases'][1]['workers']['image']=5
        self.assertEqual(verify(doc)['verdict'],'refuted')
        for ids in [IMAGES,REQUESTS+['t'],IMAGES+['i0']]:
            doc=fixture()
            doc['cases'][0]['results']=ids
            self.assertEqual(verify(doc)['verdict'],'refuted')

    def test_wrong_queue_and_order(self):
        doc=fixture()
        rows=doc['cases'][0]['events']
        next(d for k,lane,d in rows if k=='snapshot')['queued']=['i4']
        with self.assertRaises(ValueError):
            verify(doc)
        doc=fixture()
        rows=doc['cases'][1]['events']
        i=rows.index(['enq','image','i4'])
        rows[i],rows[i+1]=rows[i+1],rows[i]
        with self.assertRaises(ValueError):
            verify(doc)
