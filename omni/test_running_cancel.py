"""Deterministic event traces, including counterexamples to early worker release."""
import unittest

from omni.running_cancel import report
from omni.running_cancel_check import verify


def empty():
    return dict(pending=[],queued=[],counts={},claims={},aborts=[],speculative=[],cancelled=0,outputs=0)


def arm(cancel):
    events=[]
    workers=dict(q=1,r=2,s=3,u=4,v=1,w=5,x=1,y=5)
    active={k:workers[k] for k in 'qrsu'}
    before=dict(empty(),pending=list('qrsu'),queued=['v'],counts={'v':1},running=list('qrsu'),
                active=active,aborted_running=False)
    data=dict(limits=dict(image=4,text=1),events=events,workers=workers,joined=True,before=before,
              after=before.copy(),final=dict(image=empty(),text=empty()))

    def add(key,steps):
        lane='text' if key in 'wy' else 'image'
        events.extend([event,lane,key] for event in steps.split())

    begin='route put get dispatch start'
    finish='done publish retire'
    for key in 'qrsu':
        add(key,begin)
    add('v','route put before')
    if cancel:
        data['freed']=dict(before,pending=list('rsu'),running=list('rsu'),cancelled=1,aborted_running=True)
        data['after']=dict(data['freed'],pending=list('rsuv'),queued=[],counts={})
        add('q','abort freed')
        add('v','get dispatch')
    add('v','after')
    add('w',begin+' '+finish)
    add('q','release done retire' if cancel else 'release '+finish)
    if not cancel:
        add('v','get dispatch')
    add('v','start '+finish)
    for key in 'xy':
        add(key,begin+' '+finish)
    for key in 'rsu':
        add(key,'release '+finish)
    for key in ('vxrsuwy' if cancel else 'qvxrsuwy'):
        add(key,'drain')
    return data


def pair():
    return dict(control=arm(False),candidate=arm(True))


class RunningCheck(unittest.TestCase):
    def test_realistic_schedule(self):
        trace=pair()
        self.assertEqual(verify(trace)['verdict'],'supported')
        self.assertIn('通知释放名额时',report(dict(trace=trace)))

    def test_lock_and_worker_evidence_mandatory(self):
        for key in ('before','freed','after','workers','joined','final'):
            trace=pair()
            del trace['candidate'][key]
            self.assertEqual(verify(trace)['verdict'],'undetermined',key)

    def test_control_cannot_dispatch_before_slot_is_free(self):
        trace=pair()
        events=trace['control']['events']
        for step in ('get','dispatch'):
            event=[step,'image','v']
            events.remove(event)
            events.insert(events.index(['after','image','v']),event)
        self.assertEqual(verify(trace)['verdict'],'undetermined')

    def test_no_success_by_absence(self):
        for action,key in [('retire','q'),('dispatch','v'),('publish','w'),('drain','x')]:
            trace=pair()
            trace['candidate']['events'].remove([action,'text' if key=='w' else 'image',key])
            self.assertEqual(verify(trace)['verdict'],'undetermined',action)

    def test_invalid_publication_or_duplicate(self):
        for action,lane,key in [('publish','image','q'),('start','image','r'),('publish','text','y')]:
            trace=pair()
            events=trace['candidate']['events']
            events.insert(events.index(['retire','image','q']),[action,lane,key])
            self.assertEqual(verify(trace)['verdict'],'refuted',key)

    def test_fifth_cannot_compute_while_four_held(self):
        trace=pair()
        events=trace['candidate']['events']
        events.remove(['start','image','v'])
        events.insert(events.index(['release','image','q']),['start','image','v'])
        self.assertEqual(verify(trace)['verdict'],'refuted')

    def test_stale_state(self):
        trace=pair()
        trace['candidate']['final']['image']['cancelled']=1
        self.assertEqual(verify(trace)['verdict'],'refuted')

    def test_wrong_queue_or_ownership_not_evidence(self):
        trace=pair()
        events=trace['candidate']['events']
        events[events.index(['abort','image','q'])][1]='text'
        self.assertNotEqual(verify(trace)['verdict'],'supported')

    def test_retained_logical_slot(self):
        trace=pair()
        trace['candidate']['freed']['pending']=list('qrsu')
        self.assertEqual(verify(trace)['verdict'],'refuted')
