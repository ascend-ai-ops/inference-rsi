import ast
import unittest
from pathlib import Path

from omni import capacity, processor_reference as ref


ROOT=Path(__file__).resolve().parents[1]


class ProcessorReference(unittest.TestCase):
    def test_order_matters(self):
        self.assertNotEqual(ref.digest(ref.MEDIA),ref.digest(ref.MEDIA[::-1]))
        self.assertNotEqual(ref.digest([['a',1],['b',2]]),ref.digest([['b',2],['a',1]]))

    @unittest.skipUnless(capacity.source_dir(ROOT).is_dir(),'requires local Omni snapshot')
    def test_only_insert_one_check(self):
        data,_=ref.sources(ROOT)
        tree=ast.parse(data[ref.FILES[0]])
        node,=[x for x in ast.walk(tree) if getattr(x,'name',None)=='preprocess_multimodal']
        original=ast.dump(node)
        guarded=ref.inject(node)
        i,=[i for i,stmt in enumerate(guarded.body)
            if ast.dump(stmt)==ast.dump(ast.parse('if self.cancelled(payload): return payload').body[0])]
        self.assertEqual(guarded.body[i+1].value.func.attr,'processor')
        guarded.body.pop(i)
        self.assertEqual(ast.dump(guarded),original)
        self.assertEqual(ast.dump(node),original)
        for enabled in (False,True):
            with ref.functions(data,None,enabled) as funcs:
                self.assertIsNone(funcs['compute_image_cache_key'](ref.MEDIA))
                self.assertIsNone(funcs['compute_audio_cache_key']([]))
                self.assertEqual(funcs['MiniCPMOPipelineState'](prompt={'a':1}).to_dict(),{'prompt':{'a':1}})
