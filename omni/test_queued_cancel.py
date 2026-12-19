"""Counterexamples for the fixed, paired cancellation protocol."""
from types import SimpleNamespace as NS
import unittest

from omni.queued_cancel import report, route
from omni.queued_cancel_check import verify


def empty():
    return dict(pending=[],queued=[],counts={},claims={},aborts=[],speculative=[],cancelled=0,outputs=0)


def arm(cancel):
    events=[]
    def record(key,steps):
        lane='text' if key in 'wy' else 'image'
        events.extend([action,lane,key] for action in steps.split())
    begin='route put get dispatch start'
    for key in 'qrsu':
        record(key,begin)
    record('v','route put before')
    if cancel:
        record('v','abort')
    record('v','after')
    record('w',begin+' done publish')
    record('x','route put')
    record('q','release done publish')
    record('v','get drop' if cancel else 'get dispatch start done publish')
    record('x','get dispatch start done publish')
    record('y',begin+' done publish')
    for key in 'rsu':
        record(key,'release done publish')
    for key in ('qxrsuwy' if cancel else 'qvxrsuwy'):
        record(key,'drain')
    before=dict(empty(),pending=list('qrsu'),queued=['v'],counts={'v':1})
    return dict(limits=dict(image=4,text=1),events=events,before=before,
                after=dict(before,aborts=['v'] if cancel else []),joined=True,
                final=dict(image=empty(),text=empty()))


def pair():
    return dict(control=arm(False),candidate=arm(True))


class CancelCheck(unittest.TestCase):
    def test_observed_drop(self):
        trace=pair()
        self.assertEqual(verify(trace)['verdict'],'supported')
        self.assertIn('drop',report(dict(trace=trace)))

    def test_does_not_use_identifier_for_routing(self):
        request=NS(inputs=[{'role':'user','content':[dict(type='text',text='query')]}],
                   params={},metadata={})
        msg=NS(request=request,request_id='v')
        self.assertEqual(route(msg),'text')
        request.inputs[0]['content'].append(dict(type='image_url',image_url={'url':'fixture'}))
        self.assertEqual(route(msg),'image')

    def test_absence_does_not_prove_cancellation(self):
        for action in ('drop','before','after'):
            trace=pair()
            trace['candidate']['events'].remove([action,'image','v'])
            self.assertEqual(verify(trace)['verdict'],'undetermined',action)

    def test_evidence_gate(self):
        for arm_name in ('candidate','control'):
            trace=pair()
            trace[arm_name]['joined']=False
            self.assertEqual(verify(trace)['verdict'],'undetermined')
            trace=pair()
            trace[arm_name]['before']['claims']={'v':1}
            self.assertEqual(verify(trace)['verdict'],'undetermined')

    def test_control_anomaly(self):
        trace=pair()
        trace['control']['events'].remove(['publish','image','v'])
        self.assertEqual(verify(trace)['verdict'],'undetermined')

    def test_false_success(self):
        for step in (['start','image','r'],['start','image','v'],['publish','image','v'],['publish','text','y']):
            trace=pair()
            events=trace['candidate']['events']
            events.insert(events.index(['drop','image','v'])+1,step)
            self.assertEqual(verify(trace)['verdict'],'refuted',step)

    def test_residual_records(self):
        for name,remaining in [('aborts',['v']),('speculative',['v']),('pending',['x']),('cancelled',1)]:
            trace=pair()
            trace['candidate']['final']['image'][name]=remaining
            self.assertEqual(verify(trace)['verdict'],'refuted',name)

    def test_text_did_not_finish_before_release(self):
        trace=pair()
        events=trace['candidate']['events']
        output=['publish','text','w']
        events.remove(output)
        events.insert(events.index(['release','image','q'])+1,output)
        self.assertEqual(verify(trace)['verdict'],'refuted')
