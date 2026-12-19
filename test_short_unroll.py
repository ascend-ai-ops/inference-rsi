import json
from pathlib import Path
import platform
import shutil
import tempfile
import unittest
from unittest.mock import patch

import feedback
import loop
from omni import short_unroll as bench
from omni import short_layout


def doc(folder):
    blocks=[]
    (folder/'lookup.s').write_text('fixture')
    for seed in range(34051,34056):
        raw={}
        for n in bench.LENGTHS:
            pairs=[dict(order=order,a=100,b=80) for order in ['AB','BA']*5]
            raw[str(n)]=dict(repeats=(2_000_000+n-1)//n,pairs={'short3':pairs},
                             tiles=[dict(n=n,verified=['baseline','short3'])])
        blocks.append(dict(seed=seed,raw=raw))
    return dict(arch='arm64',os='Darwin',baseline='short4',candidate='short3',affinity='default',
                threads=1,blocks=blocks,compiler=dict(live={'3':0,'4':0},
                disassembly_sha256=loop.digest(folder/'lookup.s')))


class ShortTest(unittest.TestCase):
    def test_invalid_length(self):
        for n in (0,1,3,4,11,13,24):
            with self.assertRaises(ValueError):
                bench.measure(bytes(n),{},None,None)

    @unittest.skipUnless(platform.machine() in ('arm64','aarch64') and
                         (shutil.which('objdump') or shutil.which('llvm-objdump')) and
                         (shutil.which('cc') or shutil.which('clang')), 'needs ARM64 tools')
    def test_actual_assembly(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            ops,driver,c=bench.compile_pair(folder)
            table=bench.base.lookup_table()
            for n in bench.LENGTHS:
                data=bytes(i%256 for i in range(n))
                args,y,_=bench.base.buffers(data,table,ops)
                for fn in ops.values():
                    bench.C.memset(y,0xa5,bench.C.sizeof(y))
                    driver(fn,*args,3)
                    self.assertEqual(bytes(y),b'\xa5'*4+bench.base.reference(data,table)+b'\xa5'*4)
            dump=(folder/'lookup.s').read_text()
            with self.assertRaises(ValueError):
                short_layout.verify(dump.replace('str','stp'),c['live'])
            with self.assertRaises(ValueError):
                short_layout.verify(dump,{'3':32,'4':0})

    def test_independent_gates(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(short_layout,'verify'):
            folder=Path(tmp)
            data=doc(folder)
            def grade():
                (folder/'pairs.json').write_text(json.dumps(data))
                return feedback.compare_short(folder)
            pairs=[p for b in data['blocks'] for p in b['raw']['12']['pairs']['short3']]
            for i in range(10):
                pairs[i]['b']=120
            self.assertTrue(grade()['hypothesis_supported'])
            pairs[10]['b']=120
            self.assertFalse(grade()['hypothesis_supported'])
            for p in pairs:
                p['b']=120
            self.assertEqual(grade()['punish'],3)
            data['blocks'][0]['raw']['12']['tiles'][0]['n']=13
            with self.assertRaises(ValueError):
                grade()
