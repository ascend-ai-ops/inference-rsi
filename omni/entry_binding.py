"""Replay a separate request-argument channel against the original four marks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import time

if __package__:
    from . import trace_binding as original
else:
    import trace_binding as original


BASELINE='389f2f70a087d9632539d71d1fe00e6a507fbef00c4ede5f6832e0529a6b0525'
ORDERS=list(permutations(range(4)))
CASES=['clean_first']+[f'swap-{i}' for i in range(1,24)]+[
    'stale_request','stale_entry','stage_late','call_early','wrong_round','clean_reuse']
LIMITS=('普通 CPU 本机合成四图并发，使用实验路由的原包装及替身处理器。仅测采集正确性。'
        '入口由调度请求和图像参数独立提供，四标记取上下文。真实服务能否保留这两个入口参数尚未验证。'
        '若入口和上下文共享同一错误身份，内部一致不能证明真实归属。未补写历史记录，不推断性能或鲲鹏收益。')


@dataclass(frozen=True)
class Request:
    rid:str
    n:int


@dataclass(frozen=True)
class Image:
    request:Request
    body:object

    def __call__(self):
        return self.body()


def record_entry(sink,kind,req):
    # Neither the context label nor the test oracle supplies identity here.
    sink(dict(kind=kind,rid=req.rid,n=req.n,pid=os.getpid(),
              tid=threading.get_native_id(),wall=time.monotonic_ns()))


def anchored(events,entries,requests,n):
    """Require both physical entry points. No case labels or truth argument."""
    if len(entries)!=8 or not original.accept(events,requests):
        return False
    indexed={}
    for e in entries:
        if (e.get('kind') not in ('call','stage') or e.get('rid') not in requests
                or any(type(e.get(k))!=int for k in ('pid','tid','n','wall')) or e['n']!=n):
            return False
        key=e['rid'],e['kind']
        if key in indexed:
            return False
        indexed[key]=e
    for rid in requests:
        start,call,finish,_=[e for e in events if e['rid']==rid]
        stage=indexed[rid,'stage']
        body=indexed[rid,'call']
        if any((x['pid'],x['tid'])!=(start['pid'],start['tid']) for x in (stage,body)):
            return False
        if not (start['wall']<=stage['wall']<=call['wall']<=body['wall']<=finish['wall']):
            return False
    return True


def replay(events,entries,requests,n):
    """All three decisions use the same capture. Discard IDs for containment."""
    def intervals(start,end):
        groups={}
        for event in events:
            if event['phase'] in (start,end):
                groups.setdefault(event['rid'],{})[event['phase']]=event['wall']
        return [(r[start],r[end]) for r in groups.values() if start in r and end in r]
    stages=intervals('stage_start','stage_end')
    calls=intervals('call_start','call_end')
    matches=0
    if len(stages)==len(calls)==4:
        matches=sum(all(a<=c<d<=b for (a,b),(c,d) in zip(stages,perm))
                    for perm in permutations(calls))
    return dict(matches=matches,baseline=original.accept(events,requests),
                anchored=anchored(events,entries,requests,n))


def capture(pool,process,n,case,prior):
    events,entries=[],[]
    trace=original.Trace(events.append)
    gate=threading.Barrier(4,timeout=10)
    # Actual dispatch payloads travel separately from the trace header map.
    # Fault injection can permute the header map without relabelling inputs.
    payloads=[Request(f'r{n}-{slot}',n) for slot in range(4)]
    requests=[f'r{n}-{i}' for i in range(4)]
    order=ORDERS[n] if 1<=n<=23 else ORDERS[0]

    @trace.observe
    def invoke(image):
        record_entry(entries.append,'call',image.request)
        return process(image)

    def preprocess(req,image,context_label):
        with trace.stage(context_label):
            record_entry(entries.append,'stage',req)
            gate.wait()
            invoke(image)
            gate.wait()

    def worker(i):
        tid=threading.get_native_id()
        req=payloads[i]
        carried=requests[order[i]]
        if case=='stale_request' and i==0:
            carried=prior[tid]['rid']
        # Only the scorer reads the driver's own outer and inner timestamps.
        actual=dict(rid=f'r{n}-{i}',ok=True)
        def body():
            actual['body_start']=original.truth_stamp()
            gate.wait()
            actual['body_end']=original.truth_stamp()
            return dict(pixel_values=[[SimpleNamespace(device='cpu')]])
        image=Image(req,body)
        clear=trace.current.get() is None
        actual['outer_start']=original.truth_stamp()
        preprocess(req,image,carried)
        actual['outer_end']=original.truth_stamp()
        return actual,clear and trace.current.get() is None

    results=list(pool.map(worker,range(4)))
    # Keep original call receipts for the thread-reuse counterexample.
    previous={e['tid']:e.copy() for e in entries if e['kind']=='call'}
    if case in ('stale_entry','stage_late','call_early','wrong_round'):
        first={e['kind']:e for e in entries if e['rid']==requests[0]}
        marks={e['phase']:e['wall'] for e in events if e['rid']==requests[0]}
        if case=='stale_entry':
            first['call']['wall']=prior[first['call']['tid']]['wall']
        elif case=='stage_late':
            first['stage']['wall']=marks['call_end']+1
        elif case=='call_early':
            first['call']['wall']=marks['call_start']-1
        else:
            first['call']['n']-=1
    decisions=replay(events,entries,requests,n)
    row=dict(case=case,n=n,requests=requests,events=events,entries=entries,
             truth=[r for r,_ in results],clean=all(ok for _,ok in results),**decisions)
    return row,previous


def experiment():
    if sha256(Path(original.__file__).read_bytes()).hexdigest()!=BASELINE:
        raise ValueError('archived four-mark validator changed')
    records=[]
    prior={}
    with TemporaryDirectory() as temp, ThreadPoolExecutor(4) as pool:
        folder=Path(temp)
        process=original.isolated(folder)
        for n,case in enumerate(CASES):
            row,prior=capture(pool,process,n,case,prior)
            records.append(row)
        if len((folder/'events').read_text().splitlines())!=4*len(records):
            raise ValueError('incomplete wrapper execution')
    ok=all(r['clean'] and r['anchored']==r['case'].startswith('clean_') for r in records)
    advantage=any(r['baseline'] for r in records[1:24])
    verdict='refuted' if not ok else 'supported' if advantage else 'unproven'
    return dict(records=records,verdict=verdict,source='request_arguments',correlation='context')


def render(doc):
    lines=['# 四标记整组错配的识别','',LIMITS,'',
           '每轮同时发出四个合成任务，阶段和调用均重叠。三种方法使用同一批事件。'
           '纯时间方法只数包含关系允许的匹配数，四标记基线复用上一轮代码。'
           '新方法另核对实际预处理和图像调用入口的请求、轮次、进程、线程以及时间。'
           '测试驱动在外层和处理器内部记录的真值只用于事后审核。','',
           '|场景|轮数|每轮时间匹配数|四标记接受轮数|加入口记录后接受轮数|',
           '|---|---:|---:|---:|---:|']
    for label,a,b in [('正常首轮',0,1),('整组请求标签置换',1,24),('同线程旧请求',24,25),
                      ('复用上轮入口时间',25,26),('阶段入口过晚',26,27),('调用入口过早',27,28),
                      ('调用轮次不符',28,29),('异常后正常复用',29,30)]:
        group=doc['records'][a:b]
        counts=sorted(set(r['matches'] for r in group))
        lines.append(f"|{label}|{b-a}|{','.join(map(str,counts))}|"
                     f"{sum(r['baseline'] for r in group)}|{sum(r['anchored'] for r in group)}|")
    lines+=['','四图共有 24 种标签排列，去掉原顺序后穷举其余 23 种。每种只检验一次，不能作为线上误判率。','',doc['next'],'']
    return '\n'.join(lines)


def run(out):
    doc=experiment()
    doc.update(limits=LIMITS,decision='已完成入口记录与两种对照的同批回放，按独立真值复核。',
               next='在隔离诊断中核实处理器入口是否携带独立身份。若无独立来源，保留归属未证实标记。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))
    (out/'entry_binding.md').write_text(render(doc))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
