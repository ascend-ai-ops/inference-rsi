import json
from pathlib import Path
import platform
import shutil
import tempfile
import unittest

import council
import feedback
import loop
from omni import entry_alignment, entry_layout
from test_eight_feedback import example


def layout():
    def code(offset):
        return dict(entry_mod256=0,loop_mod64=offset,loop_sha256='a'*64,prefix_sha256='b'*64)
    return dict(off32=code(32),aligned=code(0),spacing=256,same_page=True)


def simulated_dump():
    text=''
    for label,addr,offset in [('off32',0x400,96),('aligned',0x500,64)]:
        text+=f'{addr:x} <lut_{label}>:\n'
        ops=['tst x2,#0x3',f'b.eq {addr+28:x}','ldrb w4,[x0],#1',
             'ldr s0,[x3,x4,lsl #2]','str s0,[x1],#4','sub x2,x2,#1',
             f'b {addr:x}',f'cbnz x2,{addr+offset:x}','ret']
        ops+=['nop']*(offset//4-len(ops))
        ops+=['ldrb w4,[x0]','ldrb w5,[x0,#1]','ldrb w6,[x0,#2]','ldrb w7,[x0,#3]']
        ops+=[f'ldr s{i},[x3,x{i+4},lsl #2]' for i in range(4)]
        ops+=['stp s0,s1,[x1]','stp s2,s3,[x1,#8]','add x0,x0,#4',
              'add x1,x1,#16','sub x2,x2,#4','cmp x2,#4',f'b.hs {addr+offset:x}','ret']
        text+=''.join(f'{addr+4*i:x}: {op}\n' for i,op in enumerate(ops))
    return text


class AlignmentTest(unittest.TestCase):
    def test_reject_code_or_layout_changes(self):
        asm=simulated_dump()
        entry_layout.verify(asm,layout())
        for before,after in [('cbnz x2,460','cbnz x2,440'),('b.hs 540','b.hs 544'),
                             ('stp s0,s1','stp s1,s0'),('ret','nop'),('add x0,x0,#4','nop')]:
            with self.subTest(before=before), self.assertRaises(ValueError):
                entry_layout.verify(asm.replace(before,after,1),layout())
        for field,value in [('loop_mod64',32),('loop_sha256','d'*64),('prefix_sha256','c'*64)]:
            live=layout()
            live['aligned'][field]=value
            with self.assertRaises(ValueError):
                entry_layout.verify(asm,live)

    @unittest.skipUnless(platform.machine() in ('arm64','aarch64') and
                         (shutil.which('objdump') or shutil.which('llvm-objdump')) and
                         (shutil.which('cc') or shutil.which('clang')), 'needs ARM64 tools')
    def test_actual_machine_code_and_tails(self):
        with tempfile.TemporaryDirectory() as tmp:
            ops,c=entry_alignment.compile_pair(Path(tmp))
            self.assertEqual(c['live']['spacing'],256)
            table=entry_alignment.base.lookup_table()
            for n in [*range(13),255,256,257,258,259]:
                entry_alignment.base.buffers(bytes(i%256 for i in range(n)),table,ops)

    def test_gate_and_falsifier(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            (folder/'lookup.s').write_text(simulated_dump())
            doc=example()
            doc.update(baseline='off32',candidate='aligned',compiler=dict(
                live=layout(),disassembly_sha256=loop.digest(folder/'lookup.s')))
            doc['tails']=[dict(n=n,verified=['baseline','aligned'])
                          for n in [*range(13),255,256,257,258,259]]
            for i,block in enumerate(doc['blocks']):
                block['seed']=64021+i
                for group in block['raw'].values():
                    group['pairs']['aligned']=group['pairs'].pop('unroll8')
                    for t in group['tiles']:
                        t['verified']=['baseline','aligned']
            def grade():
                (folder/'pairs.json').write_text(json.dumps(doc))
                return feedback.compare_alignment(folder)
            self.assertEqual(grade()['reward'],2)
            audit=council.alignment_evidence(folder)
            self.assertEqual(audit['layout']['function_offsets'],[0,256])
            self.assertEqual(audit['layout']['loop_offsets'],[96,320])
            self.assertEqual(audit['layout']['loop_spacing'],224)
            self.assertEqual(audit['order_statistics']['224']['gain_pct_ranks_25_26'],[20,20])
            for block in doc['blocks']:
                for pair in block['raw']['wide']['pairs']['aligned']:
                    pair['b']=100
            row=grade()
            self.assertEqual((row['hypothesis_supported'],row['reward'],row['punish']),(False,0,0))
            doc['compiler']['live']['same_page']=False
            with self.assertRaises(ValueError):
                grade()
