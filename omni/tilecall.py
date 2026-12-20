"""Measure per-image vs per-tile ctypes calls on the same CPU lookup kernel."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes as C
import json
from pathlib import Path
import platform
import random
import shutil
from statistics import median
import subprocess
import sys
from time import perf_counter_ns
from unittest.mock import patch

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, defer, fresh, local_search as lut, natural, queued_cancel, segmented_text, text_route
from omni.capacity import require
from omni.tilecall_check import verify


SEED=639724
PREVIOUS='r20261220-005603-748ec5'
HISTORY={**fresh.HISTORY,PREVIOUS:'c93bedf90cd3b5969f8a5a83fb1cf2c1caa9c6ccdb718dcb29e0dc6c6c8bb0d5'}
HARNESS=fresh.HARNESS
LIMITS=('本机普通 ARM64 上五图紧接短文本的合成调度实验。两臂图 4 文 1 独立准入，共用工作池。'
        '只改变多图块图片调用 C 的粒度，包括构建参数和记录时间的成本。'
        '没有测模型、鲲鹏、昇腾或业务 TTFT，不能据此判断 GIL 的具体影响。')
WRAPPER=b"""#include <stdint.h>
#include <stddef.h>
typedef void (*kernel)(const uint8_t *, float *, size_t, const float *);
extern void unroll4(const uint8_t *, float *, size_t, const float *);
struct tile { const uint8_t *x; float *y; size_t n; };
int same_kernel(kernel fn) { return fn == unroll4; }
size_t lookup_image(const struct tile *tiles, size_t count, const float *table) {
    size_t done = 0;
    for (; done < count; ++done) {
        const struct tile *t = tiles + done;
        unroll4(t->x, t->y, t->n, table);
    }
    return done;
}
"""
FLAGS=[*lut.FLAGS[:-1],'-fno-lto']
LINK=['-fno-lto',lut.FLAGS[-1]]


class Tile(C.Structure):
    _fields_=[('x',C.c_void_p),('y',C.c_void_p),('n',C.c_size_t)]


def build(out):
    with patch.object(lut,'FACTORS',(*lut.FACTORS,3)):
        source=lut.source().encode()
    require(lut.sha(source)==natural.SOURCE)
    (out/'lookup.c').write_bytes(source)
    (out/'tiles.c').write_bytes(WRAPPER)
    cc=shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
    require(cc is not None)
    for unit in ('lookup','tiles'):
        subprocess.run([cc,*FLAGS,'-c',unit+'.c','-o',unit+'.o'],cwd=out,check=True,timeout=40)
    subprocess.run([cc,*LINK,'lookup.o','tiles.o','-o','lookup.so'],cwd=out,check=True,timeout=40)
    lib=C.CDLL(str((out/'lookup.so').resolve()))
    lib.unroll4.argtypes=[C.c_void_p,C.c_void_p,C.c_size_t,C.c_void_p]
    lib.unroll4.restype=None
    lib.lookup_image.argtypes=[C.POINTER(Tile),C.c_size_t,C.c_void_p]
    lib.lookup_image.restype=C.c_size_t
    lib.same_kernel.argtypes=[C.c_void_p]
    lib.same_kernel.restype=C.c_int
    require(lib.same_kernel(lib.unroll4)==1)
    objects={k:lut.sha((out/k).read_bytes()) for k in ('lookup.o','tiles.o')}
    meta=dict(compiler=subprocess.check_output([cc,'--version'],text=True,timeout=5).splitlines()[0],
              flags=FLAGS,link=LINK,machine=platform.machine(),function='unroll4',seed=SEED,
              wrapper=lut.sha(WRAPPER),objects=objects,same_kernel=True)
    return lib,meta


def old_inputs(db):
    seen=fresh.old_inputs(db)
    data=(db/PREVIOUS/'result.json').read_bytes()
    require(lut.sha(data)==HISTORY[PREVIOUS])
    doc=json.loads(data)
    require(doc['compiler']['seed']!=SEED)
    seen.update(d for rows in doc['loads'].values() for row in rows
                for key in 'XY' for d in row[key]['inputs'].values())
    require(len(seen)==3000)
    return seen


class PerImage(natural.Engine):
    def compute(self,payload):
        key=payload.request_id
        if self.lanes[key]!='image' or len(self.images[key])==1:
            return super().compute(payload)
        self.mark('start',key)
        tiles=self.images[key]
        begin=perf_counter_ns()
        items=(Tile*len(tiles))()
        for i,((x,ptr,n,table),_) in enumerate(tiles):
            items[i]=Tile(C.addressof(x),ptr.value,n)
        ready=perf_counter_ns()
        completed=self.batch(items,len(items),table)
        end=perf_counter_ns()
        self.foreign[key]+=1
        self.calls[key]+=completed
        self.build_times[key]=[begin,ready,end]
        self.mark('done',key)
        return tiles


def block(rng,dims,table,seen,ns,message,engines,binary,group,index):
    images,inputs,expected=natural.prepare(rng,dims,table)
    require(seen.isdisjoint(inputs.values()) and len(set(inputs.values()))==5)
    seen.update(inputs.values())
    buffers={'a':images,'b':defer.second_outputs(images)}
    payloads=list(queued_cancel.inputs(ns))[:6]
    require(''.join(p.request_id for p in payloads)==natural.KEYS)
    messages=[message(request_id=p.request_id,type='new_request',data=p) for p in payloads]
    order='AB' if index%2 else 'BA'
    candidate=engines['b']
    candidate.foreign=dict.fromkeys(images,0)
    candidate.build_times={}
    arms=defer.pair(engines,messages,buffers,binary,order,'C')
    for label,arm in arms.items():
        # The original wave increments calls once after each unroll4 return.
        # The wrapper reports how many calls it made inside the shared library.
        batch=label=='b' and len(dims)>1
        arm.update(foreign=candidate.foreign if batch else arm['calls'].copy(),
                   build=candidate.build_times if batch else {})
    return dict(group=group,index=index,order=order,inputs=inputs,expected=expected,**arms)


def collect(root,out):
    require(platform.machine().lower() in ('aarch64','arm64'))
    require(lut.sha(Path(natural.__file__).read_bytes())==HARNESS)
    require(lut.sha(Path(defer.__file__).read_bytes())==fresh.DEFER_PIN)
    history=old_inputs(root/'archive')
    modules,source=capacity.sources(root)
    ns,_=text_route.reference(root)
    lib,compiler=build(out)
    table=lut.lookup_table()
    pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,source=natural.SOURCE,
              classifier=lut.sha(Path(segmented_text.__file__).read_bytes()),
              binary=lut.sha((out/'lookup.so').read_bytes()),table=lut.sha(bytes(table)))
    loads={'224':[],'7tiles':[]}
    rng=random.Random(SEED)
    with ExitStack() as stack:
        scheduler,message=stack.enter_context(natural.scheduler_classes(modules,source['version']))
        pools={lane:stack.enter_context(ThreadPoolExecutor(n,thread_name_prefix=lane))
               for lane,n in natural.BUDGET.items()}
        for lane,pool in pools.items():
            for _ in range(natural.BUDGET[lane]):
                pool._adjust_thread_count()
            require(len(pool._threads)==natural.BUDGET[lane])
        engines={}
        for label in ('a','b'):
            factory=natural.Engine if label=='a' else PerImage
            engine=factory(scheduler,pools,lib.unroll4,True)
            if label=='b':
                engine.batch=lib.lookup_image
            stack.callback(engine.close)
            require({k:s.max_concurrency for k,s in engine.queues.items()}==natural.BUDGET)
            engines[label]=engine
        for group in range(1,6):
            for name,rows in loads.items():
                for index in range(1,11):
                    rows.append(block(rng,lut.LOADS[name],table,history,ns,message,
                                      engines,pins['binary'],group,index))
    return dict(pins=pins,loads=loads,compiler=compiler,history=HISTORY,harness=HARNESS)


def diagnostics(doc):
    stats={}
    for name,pairs in doc['loads'].items():
        summary=stats[name]={}
        for label in ('a','b'):
            arms=[p[label] for p in pairs]
            costs=[t1-t0 for arm in arms for t0,t1,_ in arm['build'].values()]
            summary[label]=dict(foreign=sum(sum(a['foreign'].values()) for a in arms),
                                tiles=sum(sum(a['calls'].values()) for a in arms),
                                spans=len(costs),build_ns=median(costs) if costs else None)
    return stats


def report(checked,counts):
    lines=['# 五图混跑时，将每图七次查表调用合成一次','',
           checked['reason']+'。'+LIMITS,'',
           'A 在 Python 中逐图块调用 unroll4。B 在图片计算开始后构建指针和长度数组，'
           '通过一次 ctypes 调用进入 C，再依原顺序调用七次同一个 unroll4。'
           '两个源文件分别编译并关闭 LTO，运行前校验函数地址相同。不拼接像素，不改变布局。'
           '224 单块走原路径。每对共用相同新输入，两臂的输出缓冲独立，每次重置、重算并立即校验。','',
           '## 时延中位数与逐对判据','',
           '整批从首张图片入队算到全部图片结果发布。文本等待从入队算到计算开始。'
           '启动差取首图入队到任一图片最早开始的时长之差。差值均为 A 减 B，正值表示 B 耗时较短。'
           '各时间列单位为 μs。缩短比例按两组整批中位数计算。','',
           '|负载|先后顺序|缩短对数|整批 A|整批 B|缩短比例|配对差中位数|三倍 MAD|文本 A|文本 B|启动差中位数|',
           '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name,stats in checked['loads'].items():
        for order,part in [('全部',stats),*stats['orders'].items()]:
            rows=stats['rows'] if order=='全部' else stats['rows'][int(order=='BA')::2]
            start=median(row[4]-row[5] for row in rows)
            a,b=part['a'],part['b']
            x,y=a['batch_ns'],b['batch_ns']
            lines.append(f"|{name}|{order}|{part['wins']} / {len(rows)}|{x/1000:.4f}|{y/1000:.4f}|{1-y/x:+.2%}|"
                         f"{part['delta_ns']/1000:+.4f}|{3*part['mad_ns']/1000:.4f}|"
                         f"{a['wait_ns']/1000:.4f}|{b['wait_ns']/1000:.4f}|{start/1000:+.4f}|")
    lines+=['','七图块整体至少 40/50 对缩短，AB 和 BA 各至少 20/25，配对差中位数严格超过三倍中位绝对偏差，'
            '且 B 文本排队中位数不增加才通过。224 仅作参照。所有负载均须通过输出、边界和调用核验。','',
            '## 每个负载每臂共 250 张图','',
            '|负载|组别|跨语言调用|处理图块|构建参数次数|构建参数中位 μs|',
            '|---|---|---:|---:|---:|---:|']
    for name,arms in counts.items():
        for label,s in arms.items():
            cost='—' if s['build_ns'] is None else f"{s['build_ns']/1000:.4f}"
            lines.append(f"|{name}|{label.upper()}|{s['foreign']}|{s['tiles']}|{s['spans']}|{cost}|")
    lines+=['','## 逐对复核，含首对、持平和回退样本','',
            '|负载|组|序号|顺序|整批差 ns|文本等待差 ns|启动差 ns|',
            '|---|---:|---:|---|---:|---:|---:|']
    for name,s in checked['loads'].items():
        for i,(a,b,ta,tb,sa,sb) in enumerate(s['rows']):
            order='BA' if i%2 else 'AB'
            lines.append(f'|{name}|{1+i//10}|{1+i%10}|{order}|{a-b}|{ta-tb}|{sa-sb}|')
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(queued_cancel.ROOT,out)
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='跨语言调用证据不完整。',next='检查输入和编译条件。')
    else:
        checked=verify(doc)
        doc.update(decision=checked['reason'],next='核对调用数、边界和输入输出。')
        if checked.get('loads') and not any(s['errors'] for s in checked['loads'].values()):
            (out/'tilecall.md').write_text(report(checked,diagnostics(doc)))
            doc['next']='分执行顺序检查整批、文本和启动差，保留失败样本。'
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
