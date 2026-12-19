"""Reorder identical pairs to test sensitivity to locality, without changing the kernel."""
import argparse
import ctypes as ct
from pathlib import Path
import platform
import random
import shutil
import statistics
import subprocess
import tempfile
import time

if __package__:
    from . import local_search as base, pair_table
else:
    import local_search as base, pair_table

def layouts(seed):
    # 65536 possible ordered pairs, each appearing exactly once.
    r=random.Random(seed)
    indices=list(range(65536))
    r.shuffle(indices)
    for width in [65536,4096,256]:
        order=sorted(indices,key=lambda k:k//width)
        yield width,b''.join(k.to_bytes(2,'little') for k in order)

def run(out):
    out.mkdir(parents=True,exist_ok=True)
    src=out/'lookup.c'
    src.write_text(pair_table.CODE)
    cc=shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
    with tempfile.TemporaryDirectory() as tmp:
        dst=Path(tmp)/'pair.so'
        subprocess.run([cc,*base.FLAGS,str(src),'-o',str(dst)],check=True,timeout=45)
        lib=ct.CDLL(str(dst))
    lut=base.lookup_table()
    lib.init.argtypes=[ct.c_void_p]
    lib.init.restype=None
    lib.init(lut)
    ops={'baseline':lib.baseline,'packed':lib.packed}
    for fn in ops.values():
        fn.argtypes=[ct.c_void_p,ct.c_void_p,ct.c_size_t,ct.c_void_p]
        fn.restype=None
    rows=[]
    for seed in (20261220,20261221):
        data={n:base.buffers(raw,lut,ops) for n,raw in layouts(seed)}
        for fn in ops.values():
            for a,_,_ in data.values():fn(*a)
        rng=random.Random(seed)
        pairs={k:[] for k in data}
        for i in range(base.ROUNDS):
            order=list(data)
            rng.shuffle(order)
            for n in order:
                args=data[n][0]
                seq='AB' if i%2==0 else 'BA'
                row=dict(order=seq)
                for s in seq:
                    fn=ops['baseline' if s=='A' else 'packed']
                    start=time.perf_counter_ns()
                    for _ in range(50):
                        fn(*args)
                    row[s.lower()]=(time.perf_counter_ns()-start)/50
                pairs[n].append(row)
        summary={n:base.assess(v) for n,v in pairs.items()}
        diff=100*(1-summary[256]['b_ns_median']/summary[65536]['b_ns_median'])
        rows.append(dict(seed=seed,median_reduction_pct=diff,summary=summary,
                         pairs=pairs,verification={n:x[2] for n,x in data.items()}))
    changes=[round(x['median_reduction_pct'],2) for x in rows]
    doc=dict(platform=platform.platform(),flags=base.FLAGS,rows=rows,
        decision=f'固定双值内核，按 256 个索引分组相对随机访问的时延降幅为 {changes}%。',
        next='在相同尺寸的真实图块上统计索引分布。禁止在生产输入上重排像素来模拟局部性。',
        limits='人工改变合成输入顺序。每次处理 65536 对，表初始化与排序均在计时外。未采集缓存计数器。')
    base.write_json(out/'result.json',doc)
    return doc

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    print(run(parser.parse_args().out)['decision'])
