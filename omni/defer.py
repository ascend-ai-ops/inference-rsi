"""Compare immediate vs delayed output verification in matched Omni A/A blocks."""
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
from unittest.mock import patch

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, local_search as lut, natural, position, queued_cancel, segmented_text, text_route
from omni.capacity import require
from omni.defer_check import verify


SEED=834021
PREVIOUS='r20261219-234940-31305d'
HISTORY={**position.HISTORY,PREVIOUS:'b100bd7c73312d1440ea22ac42500f27d7a6a6ba70130e4f99c5928dd706ffa1'}
HARNESS=position.HARNESS
LIMITS=('本机普通 ARM64 合成混跑，统计测量方法造成的差异。两个同配置调度器复用图 4 文 1 工作池，'
        '各自图文独立准入，连续提交五图和短文本。未测模型、TTFT、鲲鹏或昇腾。'
        '原顺序检验仍未通过，这次不能判定线程、缓存或解释器机制。')


def old_inputs(db):
    seen=position.old_inputs(db)
    data=(db/PREVIOUS/'result.json').read_bytes()
    require(lut.sha(data)==HISTORY[PREVIOUS])
    doc=json.loads(data)
    require(doc['compiler']['seed']!=SEED and SEED not in (natural.SEED,923771))
    seen.update(d for rows in doc['loads'].values() for p in rows for d in p['inputs'].values())
    require(len(seen)==1500)
    return seen


def second_outputs(images):
    other={}
    for key,tiles in images.items():
        other[key]=[]
        for (x,_,size,table),y in tiles:
            target=type(y)()
            other[key].append(((x,C.cast(C.byref(target,4),C.c_void_p),size,table),target))
    return other


def layout(images,origin):
    # Keep only relative extents in the local archive, including the two guards.
    regions={'input':[],'output':[]}
    for key in natural.KEYS[:-1]:
        for (x,ptr,size,_),y in images[key]:
            require(C.addressof(y)+4==ptr.value and C.sizeof(x)==size and C.sizeof(y)==4*size+8)
            for name,buf in (('input',x),('output',y)):
                regions[name].append([C.addressof(buf)-origin,C.sizeof(buf)])
    return regions


def pair(engines,messages,buffers,binary,order,mode):
    # Run the pinned wave unmodified. Instrument both arms identically and
    # retain the first result until both checks finish, even for the control.
    reset,check=natural.reset,natural.check_outputs
    arms,held,clocks={},{},{}
    first,second=order.lower()
    origin=C.addressof(buffers['a']['q'][0][0][0])

    def timed_reset(images):
        require(images is buffers[label])
        clocks[label]={'layout':layout(images,origin)}
        begin=perf_counter_ns()
        reset(images)
        clocks[label]['reset']=[begin,perf_counter_ns()]

    def validate(key):
        begin=perf_counter_ns()
        result=check(*held[key])
        clocks[key]['check']=[begin,perf_counter_ns()]
        return result

    def checkpoint(images,results):
        require(images is buffers[label] and label not in held)
        held[label]=(images,results)
        if mode=='D' and label==first:
            return None,None
        return validate(label)

    with patch.object(natural,'reset',timed_reset),patch.object(natural,'check_outputs',checkpoint):
        for label in (first,second):
            arms[label]=engines[label].wave(messages,buffers[label],binary)
        if mode=='D':
            arms[first]['outputs'],arms[first]['guards']=validate(first)
    for label in arms:
        arms[label].update(clocks[label])
        engines[label].images=None
    return arms


def block(rng,dims,table,seen,ns,message,engines,binary,group,index):
    images,inputs,expected=natural.prepare(rng,dims,table)
    require(seen.isdisjoint(inputs.values()) and len(set(inputs.values()))==5)
    seen.update(inputs.values())
    buffers={'a':images,'b':second_outputs(images)}
    payloads=list(queued_cancel.inputs(ns))[:6]
    require(''.join(p.request_id for p in payloads)==natural.KEYS)
    messages=[message(request_id=p.request_id,type='new_request',data=p) for p in payloads]
    order='AB' if index%2 else 'BA'
    # CD, DC, DC, CD balances both methods within each shape (25/25)
    # and within each arm order as closely as possible (13/12 and 12/13).
    plan=('CD','DC','DC','CD')[(10*(group-1)+index-1)%4]
    row=dict(group=group,index=index,order=order,plan=plan,inputs=inputs,expected=expected)
    for mode in plan:
        row[mode]=pair(engines,messages,buffers,binary,order,mode)
    return row


def collect(root,out):
    require(platform.machine().lower() in ('aarch64','arm64'))
    require(lut.sha(Path(natural.__file__).read_bytes())==HARNESS)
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


def context(doc):
    overview={}
    for shape,blocks in doc['loads'].items():
        stats=overview[shape]={}
        stats['extra_bytes']=sum(length for _,length in blocks[0]['C']['b']['layout']['output'])
        for mode in 'CD':
            for pos in (0,1):
                groups=[]
                for row in blocks:
                    arm=row[mode][row['order'][pos].lower()]
                    stamps={(key,a):t for a,_,key,t in arm['events']}
                    batch=max(stamps[k,'publish'] for k in 'qrsuv')-stamps['q','put']
                    wait=stamps['w','start']-stamps['w','put']
                    groups.append((batch,wait,arm['check'][1]-arm['check'][0]))
                stats[mode+str(pos+1)]=[median(col) for col in zip(*groups)]
    return overview


def report(checked,overview):
    lines=['# 两次测量之间做输出校验，会使两次启动的用时相差更大吗？','',
           checked['reason']+'。'+LIMITS,'',
           '每个区块用同一批输入连续比较两种方法。C 每次都立即校验，D 在第二次校验结束后再校验第一次。'
           '先做 C 和先做 D 各 25 个区块。两种方法共用 A、A′ 两套独立输出缓冲，均先重置，核验完成才复用。'
           'AB 为 A 先执行，BA 为 A′ 先执行。','',
           '目标区间从五图首次派发标记到任一图片最早开始计算。每个区块先算第二次耗时减第一次耗时，'
           '再用 C 差值的绝对值减 D 差值的绝对值，正数表示先后差异缩小。'
           '七图块 AB 和 BA 各自须至少 20/25 严格缩小且改善中位数为正。224 只作参照。','',
           '## 按执行顺序、分组和测量方法顺序核对','',
           '各时间列为独立中位数，单位 μs。改善取逐区块差的中位数。','',
           '|负载|臂顺序|范围|缩小 / 总数|C 有符号差|D 有符号差|C 绝对差|D 绝对差|配对改善|',
           '|---|---|---|---:|---:|---:|---:|---:|---:|']
    for shape,stats in checked['loads'].items():
        for order in ('AB','BA'):
            rows=[r for r in stats['rows'] if r['order']==order]
            splits=[('全部',rows)]
            splits.extend((f'第 {i} 组',[r for r in rows if r['group']==i]) for i in range(1,6))
            splits.extend((f'{p} 顺序',[r for r in rows if r['plan']==p]) for p in ('CD','DC'))
            for title,items in splits:
                values=[(r['c'],r['d'],abs(r['c']),abs(r['d']),r['gain']) for r in items]
                numbers='|'.join(f'{median(col)/1000:.4f}' for col in zip(*values))
                wins=sum(row[-1]>0 for row in values)
                lines.append(f'|{shape}|{order}|{title}|{wins} / {len(items)}|{numbers}|')
    lines+=['','## 其他观察量','','每项为 50 次执行的中位数。整批从第一张图入队到五图全部发布，文本等待从入队到开始执行。'
            '单独计时的校验包含图片和短文本，位于整批计时之外。额外字节按相对单缓冲增加的输出分配量计算，含边界保护，不含对象管理开销。','',
            '|负载|方案|执行位置|整批 ms|文本等待 ms|输出校验 ms|额外字节|',
            '|---|---|---|---:|---:|---:|---:|']
    for shape,s in overview.items():
        for key in ('C1','C2','D1','D2'):
            cells='|'.join(f'{v/1e6:.6f}' for v in s[key])
            lines.append(f"|{shape}|{key[0]}|{key[1]}|{cells}|{s['extra_bytes']}|")
    lines+=['','## 未缩小或持平的区块','','按组号、组内序号保留全部反例，含 224 参照。','',
            '|负载|组|序号|臂顺序|方法顺序|C 差 ns|D 差 ns|改善 ns|',
            '|---|---:|---:|---|---|---:|---:|---:|']
    for shape,stats in checked['loads'].items():
        for row in stats['rows']:
            if row['gain']<=0:
                lines.append('|'+shape+'|'+'|'.join(str(row[k]) for k in
                             ('group','index','order','plan','c','d','gain'))+'|')
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(queued_cancel.ROOT,out)
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='输出校验时序证据不足。',next='检查离线运行条件及来源指纹。')
    else:
        checked=verify(doc)
        doc.update(decision=checked['reason'],next='核对时序、预算和输出缓冲区。')
        if checked['loads']:
            (out/'defer.md').write_text(report(checked,context(doc)))
            doc['next']='按分组和执行顺序检查反例，保留原测量基线。'
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
