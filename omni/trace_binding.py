"""Opt-in diagnostics for the isolated process_image wrapper. Synthetic CPU only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from functools import wraps
import importlib.util
from itertools import permutations
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch


CASES=('clean_first','cross_thread','wrong_request','missing','duplicate','exception',
       'stale_reuse','wrong_pid','cpu_reversal','clean_reuse')
LIMITS=('本机 CPU 合成四图并发。临时复制实验路由，执行 N 分支，替身提供图像处理与设备接口。'
        '调用区间覆盖整个 process_image 包装，包括路由读取与写日志。未执行模型、昇腾算子或性能测试。'
        '结果不能补全历史记录、证明历史调用同线程或推断鲲鹏收益。')


class Trace:
    def __init__(self,sink):
        self.current=ContextVar('current_request',default=None)
        self.sink=sink

    def mark(self,phase,ok=True):
        self.sink(dict(rid=self.current.get(),phase=phase,pid=os.getpid(),tid=threading.get_native_id(),
                       wall=time.monotonic_ns(),cpu=time.thread_time_ns(),ok=ok))

    @contextmanager
    def stage(self,rid):
        token=self.current.set(rid)
        try:
            self.mark('stage_start')
            try:
                yield
            except BaseException:
                self.mark('stage_end',False)
                raise
            else:
                self.mark('stage_end')
        finally:
            self.current.reset(token)

    def observe(self,fn):
        @wraps(fn)
        def wrapped(*args,**kwargs):
            self.mark('call_start')
            try:
                value=fn(*args,**kwargs)
            except BaseException:
                self.mark('call_end',False)
                raise
            self.mark('call_end')
            return value
        return wrapped


def accept(events,requests):
    """Test the records without access to the independent driver or case labels."""
    rows={r:[] for r in requests}
    if len(rows)!=4 or len(events)!=16:
        return False
    for e in events:
        if e.get('rid') not in rows or e.get('ok') is not True:
            return False
        rows[e['rid']].append(e)
    workers=set()
    for row in rows.values():
        if [e.get('phase') for e in row]!=['stage_start','call_start','call_end','stage_end']:
            return False
        if any(type(e.get(f))!=int or e[f]<0 for e in row for f in ('wall','cpu','pid','tid')):
            return False
        ids={(e['pid'],e['tid']) for e in row}
        if len(ids)!=1 or not all(next(iter(ids))):
            return False
        workers.update(ids)
        if any(a['wall']>=b['wall'] or a['cpu']>b['cpu'] for a,b in zip(row,row[1:])):
            return False
    return len(workers)==4


class InjectedError(Exception):
    pass


class Processor:
    def __init__(self):
        self.image_processor=SimpleNamespace()

    def process_image(self,image):
        return image()


def isolated(folder):
    path=Path(__file__).resolve().parent
    src=path/'runtime/live_switch.py'
    if not src.exists():
        src=path/'live_switch.py'  # Flattened trial archive.
    dst=folder/'live_switch.py'
    dst.write_bytes(src.read_bytes())
    (folder/'variant').write_text('N')
    spec=importlib.util.spec_from_file_location('synthetic_switch',dst)
    module=importlib.util.module_from_spec(spec)
    # Only the dependencies needing native libraries or hardware are substituted.
    with patch.dict('sys.modules',adapter=SimpleNamespace(create=None),
                    affinity14=SimpleNamespace(AscendImages=lambda *a:None)):
        spec.loader.exec_module(module)
    proc=Processor()
    module.install(proc,SimpleNamespace(type='npu'))
    return proc.process_image


def truth_stamp():
    return dict(wall=time.monotonic_ns(),cpu=time.thread_time_ns(),
                pid=os.getpid(),tid=threading.get_native_id())


def corrupt(case,events,previous):
    target=case+'-0'
    calls=[e for e in events if e['rid']==target and e['phase'].startswith('call')]
    start,end=calls
    if case=='wrong_request':
        swap={target:case+'-1',case+'-1':target}
        for e in events:
            if e['phase'].startswith('call'):
                e['rid']=swap.get(e['rid'],e['rid'])
    elif case=='missing':
        events.remove(end)
    elif case=='duplicate':
        events.insert(events.index(start),start.copy())
    elif case=='stale_reuse':
        for e in calls:
            e['rid']=previous[e['tid']]
    elif case=='wrong_pid':
        for e in calls:
            e['pid']+=1
    elif case=='cpu_reversal':
        end['cpu']=start['cpu']-1


def wave(case,workers,helper,process,trace,events,file,previous):
    events.clear()
    requests=[f'{case}-{i}' for i in range(4)]
    synced=threading.Barrier(4,timeout=10)
    entered=[threading.Event() for _ in requests]
    done=[threading.Event() for _ in requests]
    offset=file.stat().st_size if file.exists() else 0

    def wait(signal):
        if not signal.wait(10):
            raise TimeoutError('ordering gate')

    def drive(i):
        rid=requests[i]
        actual=dict(rid=rid,outer_start=truth_stamp(),ok=True)
        def image():
            # The input closure, not the trace or its context, identifies the call.
            if i:
                wait(entered[i-1])
            actual['body_start']=truth_stamp()
            entered[i].set()
            if i<3:
                wait(done[i+1])
            actual['body_end']=truth_stamp()
            done[i].set()
            if case=='exception' and i==0:
                raise InjectedError
            return dict(pixel_values=[[SimpleNamespace(device='cpu')]])
        clear=trace.current.get() is None
        try:
            with trace.stage(rid):
                synced.wait()
                try:
                    if case=='cross_thread' and i==0:
                        helper.submit(copy_context().run,process,image).result(timeout=15)
                    else:
                        process(image)
                finally:
                    synced.wait()
        except InjectedError:
            actual['ok']=False
        actual['outer_end']=truth_stamp()
        return actual,clear and trace.current.get() is None

    results=list(workers.map(drive,range(4)))
    truth=[t for t,_ in results]
    # Retain the original intervals so the control sees the same physical calls
    # even where the diagnostic stream later loses or duplicates a marker.
    intervals={}
    for name,prefix in [('stages','stage'),('calls','call')]:
        intervals[name]=[[e['wall'] for e in events if e['rid']==rid and e['phase'].startswith(prefix)]
                         for rid in requests]
    matches=sum(all(s<=a<b<=t for (s,t),(a,b) in zip(intervals['stages'],perm))
                for perm in permutations(intervals['calls']))
    captured=[e.copy() for e in events]
    corrupt(case,captured,previous)
    with file.open('rb') as f:
        f.seek(offset)
        emitted=sum(json.loads(line)['mode']=='N' for line in f)
    return dict(events=captured,intervals=intervals,truth=truth,emitted=emitted,
                clean=all(x for _,x in results),interval_matches=matches,
                accepted=accept(captured,requests))


def experiment():
    records={}
    events=[]
    trace=Trace(events.append)
    with TemporaryDirectory() as td, ThreadPoolExecutor(4) as pool, ThreadPoolExecutor(1) as other:
        folder=Path(td)
        process=trace.observe(isolated(folder))
        previous={}
        for case in CASES:
            rec=wave(case,pool,other,process,trace,events,folder/'events',previous)
            records[case]=rec
            previous={x['outer_start']['tid']:x['rid'] for x in rec['truth']}
    ok=all(r['clean'] and r['accepted']==k.startswith('clean_') for k,r in records.items())
    return dict(records=records,verdict='supported' if ok else 'refuted')


def run(out):
    doc=experiment()
    doc.update(limits=LIMITS,decision='已采集正常与故障场景，按驱动真值独立判定。',
               next='待设备可用时在隔离诊断轮采集真实请求归属与双时钟。正式性能轮保持原样。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))
    names=('正常首轮','跨线程调用','两个调用互换请求标识','缺少调用结束','重复调用开始','调用抛出异常',
           '复用线程并携带上一轮请求标识','进程号错误','线程 CPU 时钟倒退','故障后复用线程')
    lines=['# 四图并发时能否正确关联图像调用','',LIMITS,'',
           '所有预处理先开始，四图都调用完成后才结束预处理。合成图像处理按 1 到 4 进入，按 4 到 1 退出。'
           '时间对照只看原始区间。故障注入在诊断流，跨线程和异常通过真实线程切换与抛错触发。','',
           '|场景|仅看时间的匹配数|诊断接受整轮|上下文已复原|原包装成功日志数|','|---|---:|---|---|---:|']
    for name,r in zip(names,doc['records'].values()):
        lines.append(f"|{name}|{r['interval_matches']}|{'是' if r['accepted'] else '否'}|"
                     f"{'是' if r['clean'] else '否'}|{r['emitted']}|")
    lines+=['','独立真值由驱动按输入记录。若连预处理和调用的请求标识一起成对交换，记录本身仍可自洽。'
            '这类错配需要外部请求记录才能识别，不能仅凭四个标记确认。']
    (out/'trace_binding.md').write_text('\n'.join(lines+['',doc['next'],'']))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    run(p.parse_args().out)
