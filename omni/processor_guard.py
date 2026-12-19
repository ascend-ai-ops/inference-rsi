"""Exercise one per-request cancellation check before MiniCPM-o's processor."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, current_thread, local
from types import SimpleNamespace as NS

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, queued_cancel as base, processor_reference as ref, text_route
from omni.capacity import require
from omni.processor_guard_check import verify


LIMITS=('本机普通 CPU 合成诊断。固定 0.2.0 真实预处理函数、提示生成、状态打包及线程调度器。'
        '媒体加载和 processor 输入输出为合成探针，使用两个不缓存的图片标识与最小张量接口。'
        '只计调用次数，不测模型精度、真实时延、鲲鹏或昇腾。')
IDS='qrsuvw'


def trial(data,ns,scheduler,guarded):
    events=[]
    lock=Lock()
    task=local()
    threads,workers,owners,inputs={},{},{},{}
    calls={k:[] for k in IDS[:-1]}
    checks,ownership,results,refs={},{},{},{}
    gates={k:Event() for k in 'qrsu'}
    reached={k:Event() for k in gates}
    published={k:Event() for k in IDS}
    retired={k:Event() for k in IDS}
    dispatched=Event()

    def log(action,lane,key):
        with lock:
            events.append([action,lane,key])

    def mark(action):
        log(action,'image',task.key)

    def hold():
        reached[task.key].set()
        require(gates[task.key].wait(35))

    async def load(images):
        require(images==ref.MEDIA)
        loaded=list(images)
        mark('load')
        return loaded

    def render(messages,**kwargs):
        result=fn['render_chat_template'](processor,messages,**kwargs)
        require(result==ref.PROMPT)
        mark('prompt')
        if task.key in 'qsu':
            hold()
        return result

    def process(*args,**kwargs):
        # Preserve positional and keyword order, including the nested image order.
        calls[task.key].append(ref.digest([list(args),list(kwargs.items())]))
        mark('call')
        if task.key=='r':
            hold()
        result=ref.processor_output()
        mark('return')
        return result

    def cancelled(payload):
        key=payload.request_id
        require(key==task.key and key not in checks)
        s=queues[owners[key]]
        with s.lock:
            future=refs[key]
            present=s.pending.get(key) is future
            aborted=future in s.aborted_futures
            require(future.running() and present!=aborted)
            checks[key]='aborted' if aborted else 'pending'
            mark('guard')
        if aborted:
            mark('skip')
        return aborted

    processor=NS(processor=process,render_chat_template=render,cancelled=cancelled,speech_enabled=False)
    opts=NS(video_fps=None,video_max_frames=None,video_min_pixels=None,video_max_pixels=None,
            video_total_pixels=None)

    def make(lane,limit):
        def observe(action,key):
            log(action,lane,key)
            if action=='dispatch' and key=='v':
                dispatched.set()

        async def compute(payload):
            key=task.key=payload.request_id
            with s.lock:
                require(owners[key]==lane and s.pending[key].running())
                refs[key]=s.pending[key]
            with lock:
                workers[key]=threads.setdefault(current_thread(),len(threads)+1)
                events.append(['start',lane,key])
            if lane=='image':
                result=await fn['preprocess_multimodal'](
                    processor,payload,ref.PROMPT,raw_images=ref.MEDIA.copy(),raw_audios=[],
                    raw_videos=[],video_options=opts,media_placeholders_placed=True)
                require(result is payload)
            else:
                payload.data='text probe'
            observe('done',key)
            return payload

        s=scheduler(compute,max_concurrency=limit)
        require(s.executor._max_workers==limit)
        base.observe(s,observe,published)
        finish=s.finish

        def retire(key,future):
            require(refs[key] is future and not future.cancelled() and future.exception() is None)
            finish(key,future)
            observe('retire',key)
            retired[key].set()

        s.finish=retire
        return s

    queues={'image':make('image',4),'text':make('text',1)}
    drivers=[Thread(target=s.start,daemon=True) for s in queues.values()]

    def enqueue(msg):
        key=msg.request_id
        require(msg.type=='new_request' and key==msg.data.request_id and key not in owners)
        lane=owners[key]=base.route(msg.data)
        inputs[key]=base.fingerprint(msg.data)
        log('route',lane,key)
        queues[lane].enqueue(msg)

    stage=NS(name='preprocessing',role='solo',aborted=set(),scheduler=NS(enqueue=enqueue))
    payloads=iter(base.inputs(ns))

    def submit(key):
        payload=next(payloads)
        require(payload.request_id==key)
        asyncio.run(ns['execute'](stage,payload))
        require(key in owners)

    def abort(key):
        lane=owners[key]
        s=queues[lane]
        future=refs[key]
        with s.lock:
            ownership[key]=[s.pending.get(key) is future,future.running()]
            log('before',lane,key)
        log('abort',lane,key)
        s.abort(key)
        with s.lock:
            ownership[key].extend([future in s.aborted_futures and key not in s.pending,future.running()])
            log('after',lane,key)

    def release(key):
        log('release',owners[key],key)
        gates[key].set()
        require(retired[key].wait(3))

    with ref.functions(data,load,guarded) as fn:
        processor.should_use_tts_template=lambda p:fn['should_use_tts_template'](processor,p)
        for driver in drivers:
            driver.start()
        try:
            for key in 'qrsu':
                submit(key)
                require(reached[key].wait(3))
            submit('v')
            state=base.snapshot(queues['image'])
            require(state['pending']==list('qrsu') and state['queued']==['v']
                    and state['counts']=={'v':1} and not state['claims'])
            abort('q')
            require(dispatched.wait(3))
            abort('r')
            release('q')
            require(retired['v'].wait(3))
            submit('w')
            require(retired['w'].wait(3))
            for key in 'rsu':
                release(key)
        finally:
            for gate in gates.values():
                gate.set()
            for s in queues.values():
                s.stop()
            for driver in drivers:
                driver.join(3)
            for s in queues.values():
                s.executor.shutdown(wait=True)
    require(all(not d.is_alive() for d in drivers))
    for lane,s in queues.items():
        while not s.outbox.empty():
            msg=s.outbox.get_nowait()
            key=msg.request_id
            require(msg.type=='result' and key==msg.data.request_id)
            results[key]=ref.digest(msg.data.data)
            log('drain',lane,key)
    return dict(events=events,limits={k:s.max_concurrency for k,s in queues.items()},workers=workers,
                joined=True,final={k:base.snapshot(s) for k,s in queues.items()},ownership=ownership,
                checks=checks,calls=calls,results=results),inputs


def collect(root):
    data,pins=ref.sources(root)
    ns,_=text_route.reference(root)
    modules,_=capacity.sources(root)
    doc=dict(pins=pins,inputs={},trace={})
    with TemporaryDirectory() as temp:
        for name,blob in modules.items():
            path=Path(temp)/'sglang_omni'/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(blob)
        sys.path.insert(0,temp)
        try:
            import sglang_omni
            from sglang_omni.scheduling import ThreadedSimpleScheduler
            from sglang_omni.scheduling.message import IncomingMessage
            require(sglang_omni.__version__==pins['version'])
            for cls in (ThreadedSimpleScheduler,IncomingMessage):
                require(Path(sys.modules[cls.__module__].__file__).resolve().is_relative_to(Path(temp).resolve()))
            for arm in ('control','candidate'):
                doc['trace'][arm],doc['inputs'][arm]=trial(data,ns,ThreadedSimpleScheduler,arm=='candidate')
        finally:
            sys.path.pop(0)
    return doc


def report(doc):
    lines=['# 取消检查能省掉哪一次调用','',LIMITS,'',
           'q 在图片加载和提示生成完成后、调用处理器前取消。r 在处理器已经开始后取消。'
           's 和 u 正常执行，v 为后继图片，w 为文本。线程号仅在组内有效。','',
           '|任务|原版调用次数|候选调用次数|原版发布|候选发布|','|---|---:|---:|---:|---:|']
    arms=list(doc['trace'][k] for k in ('control','candidate'))
    for k in IDS[:-1]:
        values=[len(a['calls'][k]) for a in arms]+[int(k in a['results']) for a in arms]
        lines.append('|'+k+'|'+'|'.join(map(str,values))+'|')
    for title,arm in zip(('原版','增加检查'),arms):
        lines+=['','## '+title,'','|请求|线程|事件序号及动作|','|---|---|---|']
        for k in IDS:
            steps=' → '.join(f'{i} {name}' for i,(name,lane,key) in enumerate(arm['events'],1) if key==k)
            lines.append(f"|{k}|{arm['workers'].get(k,'?')}|{steps}|")
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(base.ROOT)
        row=verify(doc['trace'])
        (out/'processor_guard.md').write_text(report(doc))
        doc.update(decision=row['reason'],next='核实正常请求增加一次检查的开销及实际取消频率。'
                   if row['verdict']=='supported' else '复核取消时点、请求归属和调用证据。')
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='处理器调用证据不足。',next='检查固定源码和隔离执行环境。')
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
