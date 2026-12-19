"""Unit-level guard checks independent of the sealed cases."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from omni.segmented_text import eligible
from omni.segments_trial import read_frozen
from omni.text_route import text_only


def request(*pieces):
    return SimpleNamespace(inputs=[{'role':'user','content':list(pieces)}],
                           params={'stream':True,'stop':[],'stop_token_ids':[]},metadata={})


class SegmentedText(unittest.TestCase):
    def test_default_envelope_and_immutability(self):
        r=request('alpha',{'type':'text','text':'beta'})
        r.inputs={'messages':[{'role':'system','content':'summary'},*r.inputs]}
        old=deepcopy(r)
        self.assertFalse(text_only(r))
        self.assertTrue(eligible(r))
        self.assertEqual(r,old)
        r.inputs['messages'][1]['content'][1]['extra']=None
        self.assertFalse(eligible(r))

    def test_invalid_segment_anywhere(self):
        for invalid in ('','\t',None,True,2,[],['x'],{'type':'text','text':0},
                        {'type':'other','text':'valid'}, {'text':'valid'},
                        {'type':'text','text':' ','extra':'value'}):
            with self.subTest(invalid=invalid):
                self.assertFalse(eligible(request('x',invalid,'y')))
        self.assertFalse(eligible(request()))

    def test_no_bypass_of_original_guard(self):
        r=request('alpha')
        for field,value in [('params',{'stage_params':{}}),('metadata',{'output_modalities':['audio']}),
                            ('inputs',{'messages':r.inputs,'videos':[]})]:
            obj=deepcopy(r)
            setattr(obj,field,value)
            self.assertFalse(eligible(obj))
        r.inputs[0]['role']='unknown'
        self.assertFalse(eligible(r))

    def test_unchanged_scalar_route(self):
        for value in ('', 'text', [1], None, {'messages':None}, [{'role':'user','content':'q'}]):
            obj=request()
            obj.inputs=value
            self.assertEqual(eligible(obj),text_only(obj))

    def test_changed_freeze_never_used(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'changed'
            path.write_text('{}')
            with self.assertRaises(ValueError):
                read_frozen(path)
