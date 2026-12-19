import json
from pathlib import Path
import platform
import shutil
import tempfile
import unittest

import feedback
import loop
from omni import store_pair, store_check
from test_eight_feedback import example


def sample(folder, time):
    doc = example(time)
    doc.update(baseline='str4',candidate='stp4',
               compiler=dict(disassembly_sha256=loop.digest(folder/'lookup.s')))
    doc['tails'] = [dict(n=n,verified=['baseline','stp4'])
                    for n in [*range(13),255,256,257,258,259]]
    for i,block in enumerate(doc['blocks']):
        block['seed']=44021+i
        for group in block['raw'].values():
            group['pairs']['stp4']=group['pairs'].pop('unroll8')
            for t in group['tiles']:
                t['verified']=['baseline','stp4']
    (folder/'pairs.json').write_text(json.dumps(doc))
    return doc


def simulated_dump():
    text=''
    for label,addr,stores in [('str',0x400,['str s0,[x1]','str s1,[x1,#4]',
                                          'str s2,[x1,#8]','str s3,[x1,#12]']),
                              ('stp',0x500,['stp s0,s1,[x1]','stp s2,s3,[x1,#8]'])]:
        text+=f'{addr:x} <lut_{label}>:\n'
        ops=['cmp x2,#4',f'b.hs {addr+64:x}',f'cbz x2,{addr+32:x}',
             'ldrb w4,[x0],#1','ldr s0,[x3,x4,lsl #2]','str s0,[x1],#4',
             'subs x2,x2,#1',f'b.ne {addr+8:x}','ret']+['nop']*7
        ops+=['ldrb w4,[x0]','ldrb w5,[x0,#1]','ldrb w6,[x0,#2]','ldrb w7,[x0,#3]']
        ops+=[f'ldr s{i},[x3,x{i+4},lsl #2]' for i in range(4)]
        ops+=stores+['add x0,x0,#4','add x1,x1,#16','sub x2,x2,#4','cmp x2,#4',
                     f'b.hs {addr+64:x}',f'b {addr+8:x}']
        text+=''.join(f'{addr+4*i:x}: {op}\n' for i,op in enumerate(ops))
    return text


class StorePairTest(unittest.TestCase):
    def test_instruction_guard(self):
        code=simulated_dump()
        store_check.verify(code)
        for part in ('stp s2,s3,[x1,#8]','ldrb w4,[x0]','add x1,x1,#16',
                     'b.hs 540','b 508','lut_str','str s0,[x1],#4'):
            with self.subTest(part=part), self.assertRaises(ValueError):
                store_check.verify(code.replace(part,'nop',1))

    @unittest.skipUnless(platform.machine() in ('arm64','aarch64') and
                         (shutil.which('objdump') or shutil.which('llvm-objdump')) and
                         (shutil.which('cc') or shutil.which('clang')), 'needs ARM64 tools')
    def test_linked_functions(self):
        with tempfile.TemporaryDirectory() as tmp:
            ops,_=store_pair.compile_pair(Path(tmp))
            table=store_pair.base.lookup_table()
            for n in [*range(13),255,256,257,258,259]:
                store_pair.base.buffers(bytes(i%256 for i in range(n)),table,ops)

    def test_score_and_invalid_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            dump=folder/'lookup.s'
            dump.write_text(simulated_dump())
            for time,expected in [(80,(True,2,0)),(100,(False,0,0)),(105,(False,0,3))]:
                sample(folder,time)
                row=feedback.compare_stores(folder)
                self.assertEqual((row['hypothesis_supported'],row['reward'],row['punish']),expected)
                self.assertEqual(row['topic'],'arm64/stp-vs-str')
                self.assertEqual(len(row['block_stats']['7tiles']),5)
            doc=sample(folder,80)
            doc['tails'][0]['verified'].pop()
            (folder/'pairs.json').write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                feedback.compare_stores(folder)
            sample(folder,80)
            dump.write_text(simulated_dump().replace('s2,s3','s3,s2'))
            with self.assertRaises(ValueError):
                feedback.compare_stores(folder)
            sample(folder,80)
            with self.assertRaises(ValueError):
                feedback.compare_stores(folder)
