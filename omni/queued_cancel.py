"""Paired local queue cancellation probe. Real dispatch, synthetic work."""
import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, segmented_text, text_route
from omni.queued_cancel_check import verify

ROOT=Path(__file__).resolve().parents[1]
HELD='qrsu'
KEYS=HELD+'vwxy'
LIMITS=('普通 CPU 合成事件，固定 SGLang Omni 0.2.0 本地快照。使用真实请求构造、阶段入口和调度器，'
        '通过测试适配层分队列，图片名额 4、文本名额 1。未加载模型、解码图片或测试鲲鹏、昇腾及服务时延。')


def inputs(ns):
    for key,media in zip(KEYS,[True]*5+[False,True,False]):
        parts=[dict(type='text',text='query')]
        if media:
            parts.append(dict(type='image_url',image_url={'url':'fixture'}))
        client=ns['GenerateRequest'](messages=[ns['Message']('user',parts)])
        request=ns['build_omni_request'].__func__(client)
        yield ns['StagePayload'](key,request,None)


def route(payload):
    return 'text' if segmented_text.eligible(payload.request) else 'image'


def fingerprint(payload):
    request=payload.request
    raw=json.dumps([request.inputs,request.params,request.metadata],sort_keys=True)
    return sha256(raw.encode()).hexdigest()


def snapshot(s):
    with s.lock,s.inbox.mutex:
        return dict(pending=sorted(s.pending),queued=[msg.request_id for msg in s.inbox.queue
                    if msg.type=='new_request'],claims=dict(s.inbox.claimed_counts),
                    counts=dict(s.inbox.request_counts),aborts=sorted(s.queued_aborts),
                    speculative=sorted(s.speculative_aborts),cancelled=len(s.aborted_futures),
                    outputs=s.outbox.qsize())


def observe(s,mark,published):
    """Record queue and pool boundaries without replacing their concurrency policy."""
    put,get=s.inbox._put,s.inbox._get
    submit,consume,publish=s.executor.submit,s.consume_reachable_tombstone,s.outbox._put

    def enqueue(msg):
        put(msg)
        if msg.type=='new_request':
            mark('put',msg.request_id)

    def dequeue():
        msg=get()
        if msg.type=='new_request':
            mark('get',msg.request_id)
        return msg

    def dispatch(fn,payload):
        mark('dispatch',payload.request_id)
        return submit(fn,payload)

    def check(key):
        dropped=consume(key)
        if dropped:
            mark('drop',key)
        return dropped

    def send(msg):
        publish(msg)
        mark('publish',msg.request_id)
        published[msg.request_id].set()

    s.inbox._put,s.inbox._get=enqueue,dequeue
    s.executor.submit,s.consume_reachable_tombstone,s.outbox._put=dispatch,check,send


def trial(ns,scheduler,limit,cancel):
    events=[]
    lock=Lock()
    owners={}
    digests={}
    gates={k:Event() for k in HELD}
    started={k:Event() for k in KEYS}
    published={k:Event() for k in KEYS}

    def log(event,lane,key):
        with lock:
            events.append([event,lane,key])

    def make(lane,slots):
        def mark(event,key):
            log(event,lane,key)

        def compute(payload):
            key=payload.request_id
            mark('start',key)
            started[key].set()
            if key in gates and not gates[key].wait(30):
                raise TimeoutError('gate')
            mark('done',key)
            return key

        s=scheduler(compute,max_concurrency=slots)
        observe(s,mark,published)
        return s

    queues={'image':make('image',limit),'text':make('text',1)}
    drivers=[Thread(target=s.start,daemon=True) for s in queues.values()]

    def enqueue(msg):
        key=msg.request_id
        capacity.require(msg.type=='new_request' and key==msg.data.request_id and key not in owners)
        lane=route(msg.data)
        digests[key]=fingerprint(msg.data)
        owners[key]=lane
        log('route',lane,key)
        queues[lane].enqueue(msg)

    stage=SimpleNamespace(name='preprocessing',role='solo',aborted=set(),
                          scheduler=SimpleNamespace(enqueue=enqueue))
    payloads=iter(inputs(ns))

    def submit():
        payload=next(payloads)
        asyncio.run(ns['execute'](stage,payload))
        capacity.require(payload.request_id in owners)

    def release(key):
        log('release',owners[key],key)
        gates[key].set()

    def inspect(tag):
        state=snapshot(queues[owners['v']])
        log(tag,owners['v'],'v')
        return state

    for driver in drivers:
        driver.start()
    try:
        for key in HELD:
            submit()
            capacity.require(started[key].wait(3))
        submit()
        before=inspect('before')
        capacity.require(before['pending']==list(HELD) and before['queued']==['v']
                         and before['counts']=={'v':1} and not before['claims'])
        if cancel:
            log('abort',owners['v'],'v')
            queues[owners['v']].abort('v')
        after=inspect('after')
        submit()
        capacity.require(published['w'].wait(3))
        submit()
        release('q')
        # With three slots still held, the successor must cross the fifth image.
        capacity.require(published['x'].wait(3))
        submit()
        capacity.require(published['y'].wait(3))
        for key in HELD[1:]:
            release(key)
        for key in HELD:
            capacity.require(published[key].wait(3))
    finally:
        for gate in gates.values():
            gate.set()
        for s in queues.values():
            s.stop()
        for driver in drivers:
            driver.join(3)
        for s in queues.values():
            s.executor.shutdown(wait=True)
    capacity.require(all(not d.is_alive() for d in drivers))
    for lane,s in queues.items():
        while not s.outbox.empty():
            msg=s.outbox.get_nowait()
            capacity.require(msg.type=='result' and msg.request_id==msg.data)
            log('drain',lane,msg.request_id)
    return dict(limits={k:s.max_concurrency for k,s in queues.items()},
                before=before,after=after,events=events,joined=True,
                final={k:snapshot(s) for k,s in queues.items()}),digests


def collect(root):
    data,source=capacity.sources(root)
    ns,_=text_route.reference(root)
    trace={}
    inputs_by_arm={}
    with TemporaryDirectory() as temp:
        for name,content in data.items():
            path=Path(temp)/'sglang_omni'/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(content)
        sys.path.insert(0,temp)
        try:
            import sglang_omni
            from sglang_omni.scheduling import ThreadedSimpleScheduler as scheduler
            from sglang_omni.scheduling.message import IncomingMessage
            capacity.require(sglang_omni.__version__==source['version'])
            for module in (scheduler.__module__,IncomingMessage.__module__):
                capacity.require(Path(sys.modules[module].__file__).resolve().is_relative_to(Path(temp).resolve()))
            for name,cancel in [('control',False),('candidate',True)]:
                trace[name],inputs_by_arm[name]=trial(ns,scheduler,source['limit'],cancel)
        finally:
            sys.path.pop(0)
    return dict(trace=trace,inputs=inputs_by_arm,scheduler=source['fingerprint'],
                entry=text_route.PIN,version=source['version'],
                classifier=sha256(Path(segmented_text.__file__).read_bytes()).hexdigest())


def report(doc):
    lines=['# 第五图排队时取消','',LIMITS,'','q、r、s、u 为首四图，v 为第五图，w 为短文本，x、y 为后继图、文。'
           '事件按观测顺序排列，无时延含义。','']
    for arm,title in [('control','原样放行'),('candidate','按归属取消')]:
        data=doc['trace'][arm]
        lines+=['## '+title,'','|请求|队列|事件序号及动作|','|---|---|---|']
        for key in KEYS:
            series=[(n,e,lane) for n,(e,lane,k) in enumerate(data['events'],1) if k==key]
            steps=' → '.join(f'{n} {e}' for n,e,_ in series)
            lines.append(f'|{key}|{series[0][2] if series else "?"}|{steps}|')
        lines+=['','图队列操作前后及退出后双队列状态','', '~~~json',
                json.dumps({k:data[k] for k in ('before','after','final')},indent=2),'~~~','']
    return '\n'.join(lines)


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(ROOT)
        checked=verify(doc['trace'])
        (out/'queued_cancel.md').write_text(report(doc))
        doc.update(decision=checked['reason'],next='核验运行中取消后实际工作线程释放时间及后继调度。'
                   if checked['verdict']=='supported' else '复核取消、事件和排空证据。')
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='取消证据不足。',next='检查固定源码与事件信号。')
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
