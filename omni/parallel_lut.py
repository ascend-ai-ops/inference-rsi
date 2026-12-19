"""Four independent images per common release. Compare the same compiled LUT loops."""
import argparse
import ctypes as C
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import math
from pathlib import Path
import platform
import random
import subprocess
from tempfile import TemporaryDirectory
import threading
from unittest.mock import patch

if __package__:
    from . import local_search as base
    from .parallel_lut_check import verify
else:
    import local_search as base
    from parallel_lut_check import verify


ORIGINAL='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75'
LOADS={**base.LOADS,'672':[(672,672)],'wide':[(1600,400)]}
LIMITS=('本机普通 ARM64，合成 RGB 和热缓冲，四个常驻线程，系统默认调度，不绑核。'
        '四个工作区间重叠只表明同时在途，无法证明四个物理核持续执行。'
        '仅比较同一查表实现的展开因子，不推断鲲鹏亲和、服务性能或 TTFT。')


class Tile(C.Structure):
    _fields_=[('input',C.c_void_p),('output',C.c_void_p),('n',C.c_size_t),
              ('table',C.c_void_p),('expected',C.c_void_p)]


class Sample(C.Structure):
    _fields_=[(key,C.c_uint64) for key in ('ready','release','begin','end')]


def compile_pair(out):
    with patch.object(base,'FACTORS',(*base.FACTORS,3)):
        source=base.source()
        if base.sha(source.encode())!=ORIGINAL:
            raise ValueError('archived lookup.c changed')
        (out/'lookup.c').write_text(source)
        ops,compiler=base.compile_ops(out)
    cc=compiler['command'][0]
    subprocess.run([cc,*base.FLAGS[:-1],'-S','lookup.c','-o','lookup.s'],
                   cwd=out,check=True,timeout=40)
    gate=Path(__file__).with_name('parallel_gate.c')
    with TemporaryDirectory() as tmp:
        target=Path(tmp)/'gate.so'
        subprocess.run([cc,*base.FLAGS,str(gate),'-o',str(target)],check=True,timeout=40)
        lib=C.CDLL(str(target))
    lib.reset_gates.argtypes=[]
    lib.reset_gates.restype=None
    lib.dispatch.argtypes=[C.c_void_p,C.POINTER(Tile),C.c_int,C.c_int,C.POINTER(Sample)]
    lib.dispatch.restype=C.c_int
    return {'baseline':ops['unroll4'],'unroll3':ops['unroll3']},compiler,lib


def prepare(dims,rng,lut,ops):
    # Own input, output and reference bytes for the entire lifetime of the C pointers.
    storage=[]
    tiles=(Tile*len(dims))()
    info=[]
    for i,(w,h) in enumerate(dims):
        data=rng.randbytes(w*h*3)
        (x,ptr,n,table),y,meta=base.buffers(data,lut,ops)
        expected=b'\xa5'*4+base.reference(data,lut)+b'\xa5'*4
        storage.append((x,y,table,expected))
        tiles[i]=Tile(C.addressof(x),ptr,n,C.addressof(table),C.cast(C.c_char_p(expected),C.c_void_p))
        info.append(meta)
    return tiles,storage,info


def worker(lib,fn,tiles,repeats):
    samples=(Sample*repeats)()
    tid=threading.get_native_id()
    status=lib.dispatch(fn,tiles,len(tiles),repeats,samples)
    if status<0:
        raise RuntimeError('native gate failed')
    return tid,status==1,samples


def measure(lib,pools,data,repeats,name,fn):
    lib.reset_gates()
    futures=[pool.submit(worker,lib,fn,lane[0],repeats) for pool,lane in zip(pools,data)]
    rows=[f.result(timeout=15) for f in futures]
    spans=[]
    for batch in zip(*(r[2] for r in rows)):
        (release,)={s.release for s in batch}
        spans.append(dict(release=release,workers=[[s.ready,s.begin,s.end] for s in batch]))
    return dict(kernel=name,tids=[r[0] for r in rows],ok=[r[1] for r in rows],spans=spans)


def group(lib,pools,ops,lut,rngs,dims):
    data=[prepare(dims,rng,lut,ops) for rng in rngs]
    repeats=math.ceil(2_000_000/sum(3*w*h for w,h in dims))
    def sample(k):
        name,fn={'a':('unroll4',ops['baseline']),'b':('unroll3',ops['unroll3']),
                 'empty':('empty',None)}[k]
        return measure(lib,pools,data,repeats,name,fn)
    empty=sample('empty')
    warmup={k:sample(k) for k in 'ab'}
    pairs=[]
    for i in range(10):
        order='BA' if i%2 else 'AB'
        pairs.append(dict(order=order,**{k:sample(k) for k in order.lower()}))
    return dict(repeats=repeats,workers=[d[2] for d in data],empty=empty,warmup=warmup,pairs=pairs)


def benchmark(out):
    arch=platform.machine().lower()
    if arch not in ('arm64','aarch64'):
        raise RuntimeError('local ARM64 comparison required')
    ops,compiler,lib=compile_pair(out)
    lut=base.lookup_table()
    tails=[base.buffers(bytes(i%256 for i in range(n)),lut,ops)[2]
           for n in [*range(13),255,256,257,258]]
    blocks=[]
    with ExitStack() as stack:
        pools=[stack.enter_context(ThreadPoolExecutor(max_workers=1)) for _ in range(4)]
        for seed in range(34021,34026):
            rngs=[random.Random(seed+100000*i) for i in range(4)]
            raw={k:group(lib,pools,ops,lut,rngs,dims) for k,dims in LOADS.items()}
            blocks.append(dict(seed=seed,raw=raw))
    return dict(arch=arch,os=platform.system(),threads=4,affinity='default',
                source_sha256=ORIGINAL,compiler=compiler,baseline='unroll4',candidate='unroll3',
                tails=tails,blocks=blocks)


def report(stats):
    lines=['# 普通 ARM64 四线程 RGB 查表微测','',LIMITS,'',
           '四个线程各处理一份独立输入。A 每次循环处理四个分量，B 处理三个。'
           '从统一放行至最后一个线程完成为一批，每对先分别取各自重复批次均值。'
           '耗时列是 50 对各侧中位数，降幅为逐对 100 × (1 − B/A) 的中位数，负数表示时延增加。',
           '每组 10 对，AB 与 BA 交替，5 组独立输入。输出及两端哨兵在计时外逐次调用结束时校验。'
           '任一批四个区间无共同交集，则整轮无法确认并发优势，不删除异常样本。',
           '', '|负载|A 毫秒|B 毫秒|降幅 %|MAD 百分点|胜场 / 50|无共同交集批次 / 总批次|',
           '|---|---:|---:|---:|---:|---:|---:|']
    for shape in LOADS:
        row={key:val[shape] for key,val in stats.items() if isinstance(val,dict)}
        lines.append(f"|{shape}|{row['median_a_ns']/1e6:.6f}|{row['median_b_ns']/1e6:.6f}|"
                     f"{row['gain_pct']}|{row['mad_pct']}|{row['wins']}|"
                     f"{row['overlap_failures']}/{row['measured_batches']}|")
    lines.extend(['','各项单位为 ns。空载按 5 组空放行耗时的组均值取中位数，'
                  '不从实测扣除。启动差为实测放行至最后一个线程开始的中位数，'
                  '共同区间为最早结束与最晚开始之差，下限取零。','',
                  '|负载|空载同步|启动差|最小共同区间|中位共同区间|',
                  '|---|---:|---:|---:|---:|'])
    for shape in LOADS:
        lines.append(f"|{shape}|{stats['sync_ns'][shape]}|{stats['release_to_last_start_ns'][shape]}|"
                     f"{stats['min_overlap_ns'][shape]}|{stats['median_overlap_ns'][shape]}|")
    lines.extend(['','每组依次列出降幅百分比、MAD 百分点、胜场数。组号依种子 34021 至 34025 排列。','',
                  '|负载|组 1|组 2|组 3|组 4|组 5|','|---|---|---|---|---|---|'])
    for shape,blocks in stats['block_stats'].items():
        cells=[f"{b['gain_pct']} / {b['mad_pct']} / {b['wins']}" if b else '无效' for b in blocks]
        lines.append('|'+shape+'|'+'|'.join(cells)+'|')
    lines.extend(['','各负载须至少 40 胜且降幅大于 3 倍 MAD 才支持全负载优势。'
                  '任一负载至多 10 胜且降幅小于负 3 倍 MAD 记稳定回退。',
                  '以下记录时延未缩短的配对序号和输出异常。完整计时见 [原始记录](pairs.json)。',''])
    for shape in LOADS:
        lines.append(f"- {shape}　{stats['nonpositive_pairs'][shape]}，输出异常 {stats['output_errors'][shape]}")
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    doc=benchmark(out)
    base.write_json(out/'pairs.json',doc)
    stats=verify(json.loads((out/'pairs.json').read_text()))
    (out/'parallel_lut.md').write_text(report(stats))
    base.write_json(out/'result.json',dict(decision='普通 ARM64 四线程，从统一放行到四图完成，按原始记录复算。',
        limits=LIMITS,next='保留全部配对及并发反例，核对调度和共同区间。鲲鹏实测及混跑服务验证等待开机。'))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
