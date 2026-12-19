"""Separate scheduler admission from worker availability after in-flight abort."""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, current_thread
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, queued_cancel as base, segmented_text, text_route
from omni.capacity import require
from omni.running_cancel_check import verify


def trial(ns,scheduler,limit,cancel):
    keys=base.KEYS
    held=base.HELD
    log_lock=Lock()
    gates={k:Event() for k in held}
    started={k:Event() for k in keys}
    published={k:Event() for k in keys}
    dispatched=Event()
    owners,inputs,threads,workers,active={},{},{},{},{}
    events=[]
    trace=dict(events=events,workers=workers)

    def log(action,lane,key):
        with log_lock:
            events.append([action,lane,key])

    def make(lane,slots):
        def mark(action,key):
            log(action,lane,key)
            if key=='v' and action=='dispatch':
                dispatched.set()

        def compute(payload):
            key=payload.request_id
            with log_lock:
                worker=threads.setdefault(current_thread(),len(threads)+1)
                workers[key]=active[key]=worker
                events.append(['start',lane,key])
            started[key].set()
            if key in gates and not gates[key].wait(30):
                raise TimeoutError('worker gate')
            with log_lock:
                events.append(['done',lane,key])
                del active[key]
            return key

        s=scheduler(compute,max_concurrency=slots)
        require(s.executor._max_workers==slots)
        base.observe(s,mark,published)
        finish=s.finish

        def retire(key,future):
            finish(key,future)
            mark('retire',key)

        s.finish=retire
        return s

    queues={'image':make('image',limit),'text':make('text',1)}
    image=queues['image']
    trace['limits']={k:s.max_concurrency for k,s in queues.items()}
    drivers=[Thread(target=s.start,daemon=True) for s in queues.values()]

    def enqueue(msg):
        key=msg.request_id
        require(msg.type=='new_request' and key==msg.data.request_id and key not in owners)
        lane=base.route(msg.data)
        owners[key]=lane
        inputs[key]=base.fingerprint(msg.data)
        log('route',lane,key)
        queues[lane].enqueue(msg)

    stage=SimpleNamespace(name='preprocessing',role='solo',aborted=set(),
                          scheduler=SimpleNamespace(enqueue=enqueue))
    payloads=iter(base.inputs(ns))

    def submit():
        payload=next(payloads)
        asyncio.run(ns['execute'](stage,payload))
        require(payload.request_id in owners)

    def release(key):
        log('release',owners[key],key)
        gates[key].set()

    def capture_locked(tag):
        # Caller owns scheduler.lock. At 'freed' the real abort has removed q
        # but the scheduler cannot yet admit v. Never wait for a worker here.
        s=image
        outputs=s.outbox.qsize()
        with s.inbox.mutex,log_lock:
            trace[tag]=dict(pending=sorted(s.pending),
                    queued=[m.request_id for m in s.inbox.queue if m.type=='new_request'],
                    claims=dict(s.inbox.claimed_counts),counts=dict(s.inbox.request_counts),
                    aborts=sorted(s.queued_aborts),speculative=sorted(s.speculative_aborts),
                    cancelled=len(s.aborted_futures),outputs=outputs,active=dict(active),
                    running=sorted(k for k,f in s.pending.items() if f.running()),
                    aborted_running=first in s.aborted_futures and first.running())
            events.append([tag,'image','q' if tag=='freed' else 'v'])

    notify=image.capacity_freed.notify
    aborting=False

    def observe_notify(n=1):
        if aborting:
            capture_locked('freed')
        notify(n)

    image.capacity_freed.notify=observe_notify
    for thread in drivers:
        thread.start()
    try:
        for key in held:
            submit()
            require(started[key].wait(3))
        submit()
        with image.lock:
            first=image.pending['q']
            capture_locked('before')
        before=trace['before']
        require(before['running']==list(held) and before['queued']==['v']
                and before['counts']=={'v':1} and not before['claims']
                and len(set(before['active'].values()))==limit)
        if cancel:
            aborting=True
            log('abort',owners['q'],'q')
            queues[owners['q']].abort('q')
            aborting=False
            # Dispatch is observed at submit entry. Taking the lock below also
            # fences the actual Future installation and inbox claim release.
            require(dispatched.wait(3))
        with image.lock:
            capture_locked('after')
        submit()
        require(published['w'].wait(3))
        release('q')
        require(published['v'].wait(3))
        for probe in 'xy':
            submit()
            require(published[probe].wait(3))
        for key in held[1:]:
            release(key)
        for key in held[1:]:
            require(published[key].wait(3))
    finally:
        aborting=False
        for gate in gates.values():
            gate.set()
        for s in queues.values():
            s.stop()
        for thread in drivers:
            thread.join(3)
        for s in queues.values():
            s.executor.shutdown(wait=True)
    require(all(not d.is_alive() for d in drivers) and not active)
    for lane,s in queues.items():
        while not s.outbox.empty():
            result=s.outbox.get_nowait()
            require(result.type=='result' and result.data==result.request_id)
            log('drain',lane,result.request_id)
    trace.update(joined=True,final={k:base.snapshot(s) for k,s in queues.items()})
    return trace,inputs


def collect(root):
    data,source=capacity.sources(root)
    ns,_=text_route.reference(root)
    doc=dict(version=source['version'],scheduler=source['fingerprint'],entry=text_route.PIN,
             classifier=sha256(Path(segmented_text.__file__).read_bytes()).hexdigest(),
             harness=sha256(Path(base.__file__).read_bytes()).hexdigest(),trace={},inputs={})
    with TemporaryDirectory() as temp:
        for name,blob in data.items():
            p=Path(temp)/'sglang_omni'/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(blob)
        sys.path.insert(0,temp)
        try:
            import sglang_omni
            from sglang_omni.scheduling import ThreadedSimpleScheduler
            from sglang_omni.scheduling.message import IncomingMessage
            require(sglang_omni.__version__==source['version'])
            for cls in (ThreadedSimpleScheduler,IncomingMessage):
                require(Path(sys.modules[cls.__module__].__file__).resolve().is_relative_to(Path(temp).resolve()))
            for arm in ('control','candidate'):
                doc['trace'][arm],doc['inputs'][arm]=trial(
                    ns,ThreadedSimpleScheduler,source['limit'],arm=='candidate')
        finally:
            sys.path.pop(0)
    return doc


def report(doc):
    lines=['# 首图执行期间取消，能否提早处理第五图','',base.LIMITS,'',
           '四张图 q、r、s、u 占满四个工作线程，v 是第五图，w 是短文本，x 和 y 分别探测后继图片及文本。'
           '线程号为组内别名，事件序号只表示先后。retire 表示调度器的完成回调已返回。','']
    for arm,title in [('control','正常执行'),('candidate','取消运行中的首图')]:
        data=doc['trace'][arm]
        lines+=['## '+title,'','|图队列快照|占用准入名额|等待派发|仍占工作线程|已取消且仍在执行|',
                '|---|---|---|---|---|']
        for tag,label in [('before','干预前'),('freed','通知释放名额时'),('after','提交短文本前')]:
            if tag in data:
                s=data[tag]
                fields=[', '.join(sorted(s[k])) or '无' for k in ('pending','queued','active')]
                lines.append('|'+label+'|'+'|'.join(fields)+'|'+('是' if s['aborted_running'] else '否')+'|')
        lines+=['','|任务|工作线程|事件序号及动作|','|---|---|---|']
        for key in base.KEYS:
            steps=' → '.join(f'{i} {action}' for i,(action,lane,k) in enumerate(data['events'],1) if k==key)
            lines.append(f"|{key}|{data['workers'].get(key,'?')}|{steps}|")
        lines+=['','全部工作线程退出并取完结果后的队列状态','', '~~~json',
                json.dumps(data['final'],indent=2),'~~~','']
    return '\n'.join(lines)


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(base.ROOT)
        row=verify(doc['trace'])
        (out/'running_cancel.md').write_text(report(doc))
        doc.update(decision=row['reason'],next='核对逐图或分块检查取消信号的可行位置及额外代价。'
                   if row['verdict']=='supported' else '核对执行、派发与工作线程退出的事件证据。')
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='运行中取消证据不足。',next='检查固定源码和事件信号。')
    doc.update(limits=base.LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
