"""Retain both adjacent A/A pairs while switching to fresh image inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes as C
import json
from pathlib import Path
import platform
import random
from statistics import median
import sys
from time import perf_counter_ns

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, local_search as lut, natural, defer, queued_cancel, segmented_text, text_route
from omni.capacity import require
from omni.fresh_check import verify


SEED=951783
PREVIOUS='r20261220-003856-7fbbd3'
HISTORY={**defer.HISTORY,PREVIOUS:'1a6b5a58117523ea479340c0e47657609b8650a55c52d529ded07bb4f024c3bf'}
HARNESS=defer.HARNESS
LIMITS=('本机普通 ARM64 合成混跑，仅观察连续两对测量换图后的时差分布。两个同配置调度器复用图 4 文 1 工作池，'
        '各自图文独立准入，连续提交五图和短文本。未测模型、TTFT、鲲鹏或昇腾。'
        '延后校验假设仍被否证，本轮无法确定图片复用、线程、缓存或解释器的因果关系。')


def old_inputs(db):
    seen=defer.old_inputs(db)
    data=(db/PREVIOUS/'result.json').read_bytes()
    require(lut.sha(data)==HISTORY[PREVIOUS])
    doc=json.loads(data)
    require(doc['compiler']['seed']!=SEED and SEED not in (natural.SEED,923771,710512))
    seen.update(d for rows in doc['loads'].values() for p in rows for d in p['inputs'].values())
    require(len(seen)==2000)
    return seen


DEFER_PIN='e37072f8d442a23e36e06795f1e2f7e14a73b1daab6a3e04456b2b210177dafb'


def bind(inputs,destinations):
    bound={}
    for key,tiles in inputs.items():
        require(len(tiles)==len(destinations[key]))
        bound[key]=[]
        for ((x,_,n,table),_),((_,ptr,m,_),y) in zip(tiles,destinations[key]):
            require(n==m)
            bound[key].append(((x,ptr,n,table),y))
    return bound


def block(rng,dims,table,seen,ns,message,engines,binary,group,index):
    order='AB' if index%2 else 'BA'
    plan=('XY','YX','YX','XY')[(10*(group-1)+index-1)%4]
    row=dict(group=group,index=index,order=order,plan=plan)
    data={}
    for key in 'XY':
        begin=perf_counter_ns()
        data[key],inputs,expected=natural.prepare(rng,dims,table)
        row[key]=dict(prepare=[begin,perf_counter_ns()],inputs=inputs,expected=expected)
        require(seen.isdisjoint(inputs.values()) and len(set(inputs.values()))==5)
        seen.update(inputs.values())
    # X and Y denote preparation order. Each contributes one destination set.
    buffers={key:{label:bind(data[key],data[target]) for label,target in zip('ab','XY')}
             for key in 'XY'}
    payloads=list(queued_cancel.inputs(ns))[:6]
    require(''.join(p.request_id for p in payloads)==natural.KEYS)
    messages=[message(request_id=p.request_id,type='new_request',data=p) for p in payloads]
    row['ready']=perf_counter_ns()
    for key in plan:
        row[key].update(defer.pair(engines,messages,buffers[key],binary,order,'C'))
    # The pinned recorder uses the first input of each pair as its origin.
    # Translate both layouts to one common origin after all four checks.
    offset=C.addressof(data['Y']['q'][0][0][0])-C.addressof(data['X']['q'][0][0][0])
    for label in 'ab':
        for spans in row['Y'][label]['layout'].values():
            for span in spans:
                span[0]+=offset
    return row


def collect(root,out):
    require(platform.machine().lower() in ('aarch64','arm64'))
    require(lut.sha(Path(natural.__file__).read_bytes())==HARNESS)
    require(lut.sha(Path(defer.__file__).read_bytes())==DEFER_PIN)
    history=old_inputs(root/'archive')
    modules,source=capacity.sources(root)
    ns,_=text_route.reference(root)
    fn,compiler=natural.build(out)
    compiler.update(seed=SEED)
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
            engine=natural.Engine(scheduler,pools,fn,True)
            stack.callback(engine.close)
            require({k:s.max_concurrency for k,s in engine.queues.items()}==natural.BUDGET)
            engines[label]=engine
        for group in range(1,6):
            for name,rows in loads.items():
                for index in range(1,11):
                    rows.append(block(rng,lut.LOADS[name],table,history,ns,message,
                                      engines,pins['binary'],group,index))
    return dict(pins=pins,loads=loads,compiler=compiler,history=HISTORY,harness=HARNESS)


def report(checked):
    lines=['# 相邻两对测量换图后，第二对的启动时差是否仍然更小？','',checked['reason']+'。'+LIMITS,'',
           '每个区块先备好 X 和 Y 两批独立图片，再按 XY 或 YX 顺序各测一对。'
           '每对用同一份输入分别完整运行 A 与 A′，AB 表示 A 先，BA 表示 A′ 先。两臂输出内存独立，'
           '两对复用两套输出缓冲。每次执行前重置，执行后立即校验，保留首对全部样本。','',
           '每臂从首次图片派发标记算到任一图片最早开始。每对的有符号差为后臂减先臂。'
           '区块差值为第一对绝对差减第二对绝对差，正值表示第二对两臂的时长更接近。'
           '七图块 AB 和 BA 各须至少 20/25 严格缩小且区块差值中位数为正。224 仅作参照。','',
           '## 各列独立取中位数，单位 μs','',
           '|负载|臂顺序|范围|缩小 / 总数|首对有符号差|次对有符号差|首对绝对差|次对绝对差|区块差值|',
           '|---|---|---|---:|---:|---:|---:|---:|---:|']
    for shape,s in checked['loads'].items():
        for order in ('AB','BA'):
            rows=[r for r in s['rows'] if r['order']==order]
            parts=[('全部',rows)]
            parts.extend((f'第 {i} 组',[r for r in rows if r['group']==i]) for i in range(1,6))
            parts.extend((p,[r for r in rows if r['plan']==p]) for p in ('XY','YX'))
            for label,items in parts:
                values=[(r['first'],r['second'],abs(r['first']),abs(r['second']),r['gain']) for r in items]
                nums='|'.join(f'{median(col)/1000:.4f}' for col in zip(*values))
                wins=sum(v[-1]>0 for v in values)
                lines.append(f'|{shape}|{order}|{label}|{wins} / {len(items)}|{nums}|')
    lines+=['','## 逐区块复核，保留未缩小及持平反例','',
            '|负载|组|序号|臂顺序|图片顺序|首对差 ns|次对差 ns|区块差值 ns|结果|',
            '|---|---:|---:|---|---|---:|---:|---:|---|']
    for shape,s in checked['loads'].items():
        for r in s['rows']:
            cells='|'.join(str(r[k]) for k in ('group','index','order','plan','first','second','gain'))
            verdict='缩小' if r['gain']>0 else ('增大' if r['gain']<0 else '持平')
            lines.append(f'|{shape}|{cells}|{verdict}|')
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(queued_cancel.ROOT,out)
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='换图对照证据不足。',next='检查离线运行条件及来源指纹。')
    else:
        checked=verify(doc)
        doc.update(decision=checked['reason'],next='核对时序、预算和输出缓冲区。')
        if checked['loads']:
            (out/'fresh.md').write_text(report(checked))
            doc['next']='保留首对和次对原始记录，按图片顺序核对差异。'
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
