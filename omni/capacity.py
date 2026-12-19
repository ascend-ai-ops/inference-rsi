"""Exercise an unmodified Omni scheduler with four held tasks and a text probe."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread

FILES=('__init__.py','models/minicpm_o/config.py','models/minicpm_o/stages.py',
       'scheduling/__init__.py','scheduling/message.py','scheduling/threaded_simple_scheduler.py',
       'utils/__init__.py','utils/process.py')
PIN='102fa270bb917a2dde225bec8bf4d6470c07543b899d83797b36742375d9e73f'
IMAGES=['i0','i1','i2','i3']
LIMITS=('本机普通 CPU，固定本地 SGLang Omni 0.2.0 源码快照，无独立上游提交号。'
        '配置与工厂仅作源码核对，直接使用实际调度器和消息类，任务为合成事件。'
        '两组执行线程预算均为五，非默认线程数。未测模型、鲲鹏、昇腾或线上 TTFT。')


def source_dir(root):
    return root.parent/'repos/sglang-omni/sglang_omni'


def sources(root):
    data={k:(source_dir(root)/k).read_bytes() for k in FILES}
    hashes={k:sha256(v).hexdigest() for k,v in data.items()}
    fingerprint=sha256(b''.join(k.encode()+b'\0'+bytes.fromhex(hashes[k]) for k in FILES)).hexdigest()
    if fingerprint!=PIN:
        raise ValueError('unexpected source')
    config=ast.parse(data[FILES[1]])
    stage=next(f for f in config.body if getattr(f,'name',None)=='preprocessing_stage')
    factory=next(n for n in ast.walk(stage) if isinstance(n,ast.Call)
                 and getattr(n.func,'id',None)=='FactoryArgs')
    limit=next(ast.literal_eval(k.value) for k in factory.keywords if k.arg=='max_concurrency')
    code=ast.parse(data[FILES[2]])
    make=next(f for f in code.body if getattr(f,'name',None)=='create_preprocessing_executor')
    if limit!=4 or not any(isinstance(n,ast.Call) and getattr(n.func,'id',None)=='ThreadedSimpleScheduler'
            and any(k.arg=='max_concurrency' and getattr(k.value,'id',None)=='max_concurrency'
                    for k in n.keywords) for n in ast.walk(make)):
        raise ValueError('unexpected admission settings')
    return data,dict(fingerprint=fingerprint,hashes=hashes,limit=limit,version='0.2.0')


def require(ok):
    if not ok:
        raise ValueError('incomplete scheduler observation')


def trial(scheduler,message,limit,separate):
    events=[]
    started={i:Event() for i in IMAGES+['t']}
    gates={i:Event() for i in IMAGES}
    observed=Event()
    text_done=Event()
    def mark(kind,detail=None):
        events.append([kind,detail])

    async def task(i):
        mark('start',i)
        started[i].set()
        if i=='t':
            observed.set()
        else:
            require(gates[i].wait(20))
        mark('end',i)
        if i=='t':
            text_done.set()
        return i

    s=scheduler(task,max_concurrency=limit)
    # Observe the real queue under its mutex and Condition.wait under the scheduler lock.
    for attr,tag in (('_put','enq'),('_get','get')):
        def instrument(*args,fn=getattr(s.inbox,attr),tag=tag):
            result=fn(*args)
            msg=args[0] if args else result
            if msg.type=='new_request':
                mark(tag,msg.request_id)
            return result
        setattr(s.inbox,attr,instrument)
    original=s.capacity_freed.wait
    waiting=False
    def wait(*args,**kwargs):
        nonlocal waiting
        waiting=True
        mark('wait',list(s.pending))
        if list(s.pending)==IMAGES:
            observed.set()
        try:
            return original(*args,**kwargs)
        finally:
            waiting=False
            mark('wake')
    s.capacity_freed.wait=wait

    with ExitStack() as stack:
        sizes={'image':4,'text':1} if separate else {'shared':5}
        pools={k:stack.enter_context(ThreadPoolExecutor(n,thread_name_prefix=k,
                    initializer=s.initialize_worker)) for k,n in sizes.items()}
        text_pool='text' if separate else 'shared'
        class Router:
            def submit(self,fn,i):
                mark('dispatch',i)
                key=text_pool if i=='t' else ('image' if separate else 'shared')
                mark('route',[i,key])
                return pools[key].submit(fn,i)

            def shutdown(self,**kwargs):
                for pool in pools.values():
                    pool.shutdown(**kwargs)

        # Both arms use the same scheduler admission, callback and run_one path.
        s.executor.shutdown()
        s.executor=Router()
        driver=Thread(target=s.start,daemon=True)
        driver.start()
        try:
            for i in IMAGES:
                s.enqueue(message(request_id=i,type='new_request',data=i))
            for i in IMAGES:
                require(started[i].wait(3))
            # A real empty job must complete while all four image jobs remain held.
            pools[text_pool].submit(lambda:None).result(timeout=3)
            mark('idle',text_pool)
            s.enqueue(message(request_id='t',type='new_request',data='t'))
            require(observed.wait(3))
            with s.lock, s.inbox.mutex:
                if (waiting and list(s.pending)==IMAGES and
                    all(not f.done() for f in s.pending.values()) and
                    s.inbox.request_counts=={'t':1} and not s.inbox.claimed_counts):
                    mark('blocked',list(s.pending))
                else:
                    require(started['t'].is_set())
            mark('release','i0')
            gates['i0'].set()
            require(text_done.wait(3))
            for i in IMAGES[1:]:
                mark('release',i)
                gates[i].set()
            for _ in range(5):
                result=s.outbox.get(timeout=3)
                require(result.type=='result' and result.data==result.request_id)
                mark('out',result.request_id)
        finally:
            for gate in gates.values():
                gate.set()
            s.stop()
            driver.join(timeout=3)
        require(not driver.is_alive() and not s.pending and s.outbox.empty())
        return dict(pools={k:p._max_workers for k,p in pools.items()},limit=s.max_concurrency,events=events)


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
            cases=[trial(scheduler,IncomingMessage,source['limit'],split) for split in (False,True)]
        finally:
            sys.path.pop(0)
    return dict(source=source,trace=dict(cases=cases))


def run(out):
    from capacity_check import verify
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(Path(__file__).resolve().parents[1])
        stats=verify(doc['trace'])
        lines=['# 四图在途时短文本能否启动','',LIMITS,'',
               '两组均先占住四个图像任务，再向文本执行器提交一个探针并确认它已执行完毕。'
               '随后正式入队文本。blocked 表示实测调度器正在容量条件上等待，四图未完成且文本仍在收件队列中。'
               'release i0 允许第一张图结束，其余三张图保持阻塞直到文本执行结束。','',
               '事件行按记录顺序排列。out 表示驱动取回结果。超时不作未启动的证据。',
               '',f"源码快照指纹 `{PIN}`。配置并发上限 4。",'']
        for label,case in zip(('共用五线程','图片四线程与文本一线程'),doc['trace']['cases']):
            lines.extend(['## '+label,'','|顺序|事件|对象|','|---:|---|---|'])
            lines.extend(f'|{i}|{tag}|{detail if detail is not None else ""}|'
                         for i,(tag,detail) in enumerate(case['events'],1))
            lines.append('')
        (out/'capacity.md').write_text('\n'.join(lines))
        doc.update(decision='复核调度器事件顺序。',limits=LIMITS,
                   next='核实实机配置和请求调用链，再评估准入策略与图片吞吐之间的取舍。')
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='真实调度器采集不完整，证据不足。',
                 limits=LIMITS,next='先核对依赖、源码指纹及事件完整性。')
        import traceback
        traceback.print_exc()
    with (out/'result.json').open('x') as f:
        json.dump(doc,f,ensure_ascii=False,indent=2)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
