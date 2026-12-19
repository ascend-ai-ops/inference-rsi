"""Observe where a fifth image waits, using the same two executors in both arms."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

if __package__:
    from .capacity import require, sources
    from .split_admission_check import verify
else:
    from capacity import require, sources
    from split_admission_check import verify


IMAGES=['i0','i1','i2','i3','i4']
LIMITS=('仅限本机普通 CPU 上 SGLang Omni 0.2.0 固定源码与合成任务。静态配置上限为4，'
        '本实验总准入名额为5。工作线程相同，分流多用一个调度控制线程。未验证实际请求分类、'
        '鲲鹏、昇腾、吞吐或服务 TTFT。')


def observe(s,lane,pools,mark,full,settled):
    """Instrument the queue and the wait under their own locks. Keep real futures."""
    def enqueue(msg):
        put(msg)
        if msg.type=='new_request':
            mark('enq',lane,msg.request_id)

    def dequeue():
        msg=get()
        if msg.type=='new_request':
            mark('get',lane,msg.request_id)
        return msg

    def publish(msg):
        output(msg)
        mark('out',lane,msg.request_id)
        if msg.request_id=='t':
            settled.set()

    def waiting(*args,**kwargs):
        mark('wait',lane,list(s.pending))
        if lane!='text' and list(s.pending)==IMAGES[:s.max_concurrency]:
            full.set()
        if lane!='image' and 't' not in s.pending:
            settled.set()
        try:
            return original(*args,**kwargs)
        finally:
            mark('wake',lane,None)

    class Route:
        def submit(self,fn,key):
            pool='text' if key=='t' else 'image'
            mark('dispatch',lane,[key,pool])
            return pools[pool].submit(fn,key)

        def shutdown(self,**kwargs):
            # The same outer scope owns both pools and joins them after stop.
            pass

    put,get,output=s.inbox._put,s.inbox._get,s.outbox._put
    original=s.capacity_freed.wait
    s.inbox._put,s.inbox._get,s.outbox._put=enqueue,dequeue,publish
    s.capacity_freed.wait=waiting
    s.executor.shutdown()
    s.executor=Route()


def trial(scheduler,message,separate):
    limits={'image':4,'text':1} if separate else {'all':5}
    def route(key):
        return ('text' if key=='t' else 'image') if separate else 'all'

    events=[]
    def mark(kind,lane,value):
        events.append([kind,lane,value])

    started={k:Event() for k in IMAGES}
    gates={k:Event() for k in IMAGES}
    full,settled=Event(),Event()
    async def compute(key):
        mark('start',route(key),key)
        if key in gates:
            started[key].set()
            require(gates[key].wait(25))
        mark('end',route(key),key)
        return key

    schedulers={k:scheduler(compute,max_concurrency=n) for k,n in limits.items()}
    images=schedulers[route('i0')]
    def submit(key):
        schedulers[route(key)].enqueue(message(request_id=key,type='new_request',data=key))

    def release(key):
        mark('release',route(key),key)
        gates[key].set()

    results=[]
    def receive(s):
        msg=s.outbox.get(timeout=3)
        require(msg.type=='result' and msg.data==msg.request_id and s is schedulers[route(msg.request_id)])
        results.append(msg.request_id)

    with ExitStack() as stack:
        pools={k:stack.enter_context(ThreadPoolExecutor(n,thread_name_prefix=k,
                    initializer=images.initialize_worker)) for k,n in (('image',4),('text',1))}
        drivers=[]
        for lane,s in schedulers.items():
            observe(s,lane,pools,mark,full,settled)
            drivers.append(Thread(target=s.start,daemon=True))
            drivers[-1].start()
        try:
            for key in IMAGES[:4]:
                submit(key)
            for key in IMAGES[:4]:
                require(started[key].wait(3))
            pools['text'].submit(lambda:None).result(timeout=3)
            mark('idle',route('t'),'text')
            submit('i4')
            submit('t')
            # Same release rule for both arms. Require positive evidence of a
            # completed text result or a full text admission gate, never a delay.
            require(full.wait(3) and settled.wait(3))
            with images.lock,images.inbox.mutex:
                require(not images.inbox.claimed_counts)
                mark('snapshot',route('i0'),dict(pending=list(images.pending),
                     queued=[m.request_id for m in images.inbox.queue],
                     running=[k for k,f in images.pending.items() if f.running()]))
            release('i0')
            require(started['i4'].wait(3))
            # In unified mode the first two results may arrive in either order.
            if separate:
                receive(schedulers['text'])
                receive(images)
            else:
                receive(images)
                receive(images)
            for key in IMAGES[1:]:
                release(key)
            for _ in range(4):
                receive(images)
        finally:
            for gate in gates.values():
                gate.set()
            for s in schedulers.values():
                s.stop()
            for d in drivers:
                d.join(timeout=3)
        require(all(not d.is_alive() for d in drivers))
        require(all(not s.pending for s in schedulers.values()))
    for s in schedulers.values():
        while not s.outbox.empty():
            receive(s)
    return dict(limits={k:s.max_concurrency for k,s in schedulers.items()},
                workers={k:len(p._threads) for k,p in pools.items()},
                pools={k:p._max_workers for k,p in pools.items()},
                drivers=len(drivers),events=events,results=results)


def collect(root):
    data,source=sources(root)
    with TemporaryDirectory() as temp:
        for k,content in data.items():
            p=Path(temp)/'sglang_omni'/k
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(content)
        sys.path.insert(0,temp)
        try:
            import sglang_omni
            from sglang_omni.scheduling import ThreadedSimpleScheduler as scheduler
            from sglang_omni.scheduling.message import IncomingMessage
            require(sglang_omni.__version__==source['version'])
            for module in (scheduler.__module__,IncomingMessage.__module__):
                require(Path(sys.modules[module].__file__).resolve().is_relative_to(Path(temp).resolve()))
            cases=[trial(scheduler,IncomingMessage,split) for split in (False,True)]
        finally:
            sys.path.pop(0)
    return dict(source=source,trace=dict(cases=cases))


def report(doc):
    stats=verify(doc['trace'])
    lines=['# 第五张图片先到时，文本在哪里等待','',LIMITS,'',
           '两组都使用四个图片工作线程和一个文本工作线程。先确认四个图像任务在途，'
           '在文本池完成探针，再按顺序提交第五图和文本。统一准入上限为五，分流后图片上限四、文本上限一。',
           'out 表示结果进入调度器输出队列。以第一张图片放行前是否已有文本结果判断，'
           '观察到文本结果或文本所用调度器容量等待才允许放行。第一张图片放行后检查第五图启动和文本结果，再放行其余图片。','',
           '|方案|工作线程|调度线程|首图放行前文本完成|取回结果数|','|---|---:|---:|---|---:|']
    for idx,label in enumerate(('统一','分流')):
        lines.append(f"|{label}|{stats['workers'][idx]}|{stats['drivers'][idx]}|"
                     f"{'是' if stats['early'][idx] else '否'}|{stats['completed'][idx]}|")
    for label,case in zip(('统一','分流'),doc['trace']['cases']):
        lines.extend(['','## '+label,'','|顺序|事件|调度器|对象|','|---:|---|---|---|'])
        lines.extend(f'|{i}|{k}|{lane}|{v if v is not None else ""}|'
                     for i,(k,lane,v) in enumerate(case['events'],1))
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(exist_ok=True,parents=True)
    doc={}
    try:
        doc=collect(Path(__file__).resolve().parents[1])
        (out/'split_admission.md').write_text(report(doc))
    except Exception as exc:
        import traceback
        traceback.print_exc()
        doc['blocker']=type(exc).__name__
    doc.update(decision='按调度事件和任务唯一性复核。',limits=LIMITS,
               next='核查分类与取消路径，实际机型上另测长文本解码、图片吞吐和短文本等待。')
    with (out/'result.json').open('x') as f:
        json.dump(doc,f,ensure_ascii=False,indent=2)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',required=True,type=Path)
    run(parser.parse_args().out)
