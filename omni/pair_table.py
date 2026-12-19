"""Test a two-channel-value lookup table against the unchanged per-byte lookup."""
import argparse
import ctypes as ct
import json
from pathlib import Path
import platform
import random
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch

if __package__:
    from . import local_search as base
else:
    import local_search as base

CODE=base.BASE+"""
#include <string.h>
static float pairs[65536][2];
void init(const float *table) {
    for (size_t i=0; i<65536; ++i) {
        pairs[i][0]=table[i & 255];
        pairs[i][1]=table[i >> 8];
    }
}
void packed(const uint8_t *restrict x,float *restrict y,size_t n,const float *restrict table) {
    size_t i=0;
    for (; i+1<n; i+=2) {
        unsigned k=(unsigned)x[i] | ((unsigned)x[i+1]<<8);
        memcpy(y+i,pairs[k],2*sizeof(float));
    }
    if (i<n) y[i]=table[x[i]];
}
"""
SEEDS=(112609,112619)

def run(out):
    out.mkdir(parents=True,exist_ok=True)
    src=out/'lookup.c'
    src.write_text(CODE)
    cc=shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
    cmd=[cc,*base.FLAGS,'lookup.c','-o','pair.so']
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(src,tmp)
        subprocess.run(cmd,cwd=tmp,check=True,timeout=45)
        lib=ct.CDLL(str(Path(tmp)/'pair.so'))
    subprocess.run([cc,*base.FLAGS[:-1],'-S',str(src),'-o',str(out/'lookup.s')],check=True,timeout=45)
    ops={'baseline':lib.baseline,'packed':lib.packed}
    for fn in ops.values():
        fn.argtypes=[ct.c_void_p,ct.c_void_p,ct.c_size_t,ct.c_void_p]
        fn.restype=None
    lut=base.lookup_table()
    lib.init.argtypes=[ct.c_void_p]
    lib.init.restype=None
    t=time.perf_counter_ns()
    lib.init(lut)
    init_ns=time.perf_counter_ns()-t
    inputs=[b''.join(i.to_bytes(2,'little') for i in range(65536))]
    inputs.extend(random.Random(n).randbytes(n) for n in [0,1,2,3,5,15,32,79,30003])
    tests=[base.buffers(x,lut,ops)[2] for x in inputs]
    passed=True
    summaries={}
    for phase,seed,dims in [('search',SEEDS[0],base.LOADS),('holdout',SEEDS[1],
                              {**base.LOADS,'672':[(672,672)],'wide':[(1600,400)]})]:
        with patch.object(base,'LOADS',dims):
            stats,raw=base.measure(ops,['packed'],lut,seed)
            passed=base.passes(stats['packed']) and passed
        base.write_json(out/(phase+'.json'),dict(raw=raw,summary=stats,seed=seed))
        summaries[phase]=stats['packed']
    decision=('双值表通过本机筛选，需目标机复核。' if passed else '双值表未通过全部负载的稳定性检查，保留 1 KiB 基线。')
    todo=('跨机核对缓存事件与初始化摊销。' if passed else '固定代码与查表次数，比较集中和分散的索引分布。')
    doc=dict(decision=decision,next=todo,accepted=passed,tests=tests,init_ns=init_ns,
             summary=summaries,platform=platform.platform(),command=cmd,table_bytes=524288,
             compiler=subprocess.check_output([cc,'--version'],text=True).splitlines()[0],
             limits='本机 CPU 合成 RGB 热缓冲微测。建表计时单列，未测服务或设备性能。')
    base.write_json(out/'result.json',doc)
    return doc

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    print(run(cli.parse_args().out)['decision'])
