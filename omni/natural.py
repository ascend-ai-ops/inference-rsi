"""Paired CPU lookup workloads with ungated image and text submission."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import ctypes as C
from hashlib import sha256
import json
from pathlib import Path
import platform
import random
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import perf_counter_ns
from unittest.mock import patch

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, local_search as lut, queued_cancel as fixtures, segmented_text, text_route
from omni.capacity import require
from omni.natural_check import verify


SOURCE='6fd9d9ad47a007f3d6476896cbaf26b9b1aed8704f61b29fb6a992c5305cbf75'
SEED=481330
KEYS='qrsuvw'
BUDGET={'image':4,'text':1}
LIMITS=('普通 CPU，固定 Omni 0.2.0 调度器，合成 RGB，预分配缓冲，文本只编码短字符串。'
        '共享准入 5 与图 4 文 1 分别准入使用相同工作池。后者额外使用一个调度线程。'
        '计时包含埋点和线程调度，不含输入生成与结果校验。未测模型 TTFT、鲲鹏或昇腾。')


def build(out):
    # Use the exact previously pinned C source. Only unroll4 is ever called.
    with patch.object(lut,'FACTORS',(*lut.FACTORS,3)):
        source=lut.source().encode()
    require(lut.sha(source)==SOURCE)
    (out/'lookup.c').write_bytes(source)
    cc=shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
    require(cc is not None)
    subprocess.run([cc,*lut.FLAGS,'lookup.c','-o','lookup.so'],cwd=out,check=True,timeout=40)
    lib=C.CDLL(str((out/'lookup.so').resolve()))
    fn=lib.unroll4
    fn.argtypes=[C.c_void_p,C.c_void_p,C.c_size_t,C.c_void_p]
    fn.restype=None
    return fn,dict(compiler=subprocess.check_output([cc,'--version'],text=True,timeout=5).splitlines()[0],
                   flags=lut.FLAGS,machine=platform.machine(),function='unroll4',seed=SEED)


def prepare(rng,dims,table):
    images,inputs,expected={},{},{}
    for key in KEYS[:-1]:
        tiles=[]
        raw,ref=sha256(),sha256()
        for w,h in dims:
            size=w*h*3
            data=rng.randbytes(size)
            raw.update(data)
            ref.update(lut.reference(data,table))
            x=(C.c_uint8*size).from_buffer_copy(data)
            y=(C.c_float*(size+2))()
            tiles.append(((x,C.cast(C.byref(y,4),C.c_void_p),size,table),y))
        inputs[key]=raw.hexdigest()
        expected[key]=ref.hexdigest()
        images[key]=tiles
    expected['w']=lut.sha(b'query')
    return images,inputs,expected


def reset(images):
    for tiles in images.values():
        for _,y in tiles:
            C.memset(y,0xa5,C.sizeof(y))


def check_outputs(images,results):
    correct=True
    actual={}
    for key,tiles in images.items():
        require(results[key] is tiles)
        output=sha256()
        for _,y in tiles:
            raw=memoryview(y).cast('B')
            correct &= raw[:4]==raw[-4:]==b'\xa5'*4
            output.update(raw[4:-4])
        actual[key]=output.hexdigest()
    actual['w']=lut.sha(results['w'])
    return actual,correct


class Engine:
    def __init__(self,scheduler,pools,fn,separate):
        self.pools=pools
        self.fn=fn
        self.lock=Lock()
        self.ready=Event()
        self.limits=BUDGET if separate else {'all':5}
        self.queues={k:scheduler(self.compute,max_concurrency=n) for k,n in self.limits.items()}
        self.drivers=[]
        for s in self.queues.values():
            self.instrument(s)
            thread=Thread(target=s.start,daemon=True)
            thread.start()
            self.drivers.append(thread)

    def close(self):
        for s in self.queues.values():
            s.stop()
        for thread in self.drivers:
            thread.join(3)
        for s in self.queues.values():
            require(not s.pending and not s.inbox.request_counts and not s.inbox.claimed_counts
                    and not s.queued_aborts and not s.speculative_aborts and not s.aborted_futures
                    and s.outbox.empty())
        require(not any(t.is_alive() for t in self.drivers))

    def mark(self,action,key):
        with self.lock:
            now=perf_counter_ns()
            lane=self.lanes[key]
            self.events.append([action,lane,key,now])
            if lane=='image':
                if action=='put':
                    self.inflight+=1
                elif action=='start':
                    self.active+=1
                elif action=='done':
                    self.active-=1
                elif action=='publish':
                    self.inflight-=1
            elif action=='put':
                self.arrival=(self.active,self.inflight)
            if action=='publish':
                self.finished+=1
                if self.finished==len(KEYS):
                    self.ready.set()

    def instrument(self,s):
        put,get,send=s.inbox._put,s.inbox._get,s.outbox._put
        def enqueue(msg):
            put(msg)
            if msg.type=='new_request':
                self.mark('put',msg.request_id)

        def dequeue():
            msg=get()
            if msg.type=='new_request':
                self.mark('get',msg.request_id)
            return msg

        def publish(msg):
            send(msg)
            self.mark('publish',msg.request_id)

        engine=self
        class Router:
            def submit(self,fn,payload):
                key=payload.request_id
                pool=engine.pools[engine.lanes[key]]
                engine.mark('dispatch',key)
                return pool.submit(fn,payload)

            def shutdown(self,**kwargs):
                # Both arms borrow the same executors owned by the outer context.
                pass

        s.inbox._put,s.inbox._get,s.outbox._put=enqueue,dequeue,publish
        s.executor.shutdown()
        s.executor=Router()

    def compute(self,payload):
        key=payload.request_id
        self.mark('start',key)
        if self.lanes[key]=='image':
            result=self.images[key]
            for args,_ in result:
                self.fn(*args)
                self.calls[key]+=1
        else:
            piece=payload.request.inputs[0]['content'][0]
            result=piece['text'].encode('utf-8')
        self.mark('done',key)
        return result

    def wave(self,messages,images,binary):
        self.images=images
        self.events=[]
        self.lanes={}
        self.active=self.inflight=self.finished=0
        self.arrival=None
        self.calls={k:0 for k in images}
        self.ready.clear()
        reset(images)
        # No gates, sleeps, task repetition, or waiting for any image to start.
        for msg in messages:
            lane='text' if segmented_text.eligible(msg.data.request) else 'image'
            self.lanes[msg.request_id]=lane
            self.queues[lane if lane in self.queues else 'all'].enqueue(msg)
        require(self.ready.wait(8))
        results={}
        for s in self.queues.values():
            while not s.outbox.empty():
                msg=s.outbox.get_nowait()
                self.mark('drain',msg.request_id)
                require(msg.type=='result' and msg.request_id not in results)
                results[msg.request_id]=msg.data
        outputs,guards=check_outputs(images,results)
        active,inflight=self.arrival
        return dict(events=self.events,calls=self.calls,outputs=outputs,guards=guards,binary=binary,
                    limits={k:s.max_concurrency for k,s in self.queues.items()},
                    drivers=sum(t.is_alive() for t in self.drivers),
                    pools={k:len(pool._threads) for k,pool in self.pools.items()},
                    active=active,inflight=inflight)


@contextmanager
def scheduler_classes(data,version):
    with TemporaryDirectory() as temp:
        for name,blob in data.items():
            path=Path(temp)/'sglang_omni'/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(blob)
        sys.path.insert(0,temp)
        try:
            import sglang_omni
            from sglang_omni.scheduling import ThreadedSimpleScheduler
            from sglang_omni.scheduling.message import IncomingMessage
            require(sglang_omni.__version__==version)
            for cls in (ThreadedSimpleScheduler,IncomingMessage):
                require(Path(sys.modules[cls.__module__].__file__).resolve().is_relative_to(Path(temp).resolve()))
            yield ThreadedSimpleScheduler,IncomingMessage
        finally:
            sys.path.pop(0)


def collect(root,out):
    modules,source=capacity.sources(root)
    ns,_=text_route.reference(root)
    fn,compiler=build(out)
    table=lut.lookup_table()
    pins=dict(scheduler=source['fingerprint'],entry=text_route.PIN,
              classifier=lut.sha(Path(segmented_text.__file__).read_bytes()),source=SOURCE,
              binary=lut.sha((out/'lookup.so').read_bytes()),table=lut.sha(bytes(table)))
    loads={'224':[],'7tiles':[]}
    rng=random.Random(SEED)
    with ExitStack() as stack:
        scheduler,message=stack.enter_context(scheduler_classes(modules,source['version']))
        pools={k:stack.enter_context(ThreadPoolExecutor(n,thread_name_prefix=k)) for k,n in BUDGET.items()}
        # Start exactly the same five workers for both arms before generating input.
        for name,pool in pools.items():
            for _ in range(BUDGET[name]):
                pool._adjust_thread_count()
            require(len(pool._threads)==BUDGET[name])
        engines={}
        for key in ('a','b'):
            engine=Engine(scheduler,pools,fn,key=='b')
            stack.callback(engine.close)
            engines[key]=engine
        for group in range(1,6):
            for name,rows in loads.items():
                for index in range(1,11):
                    images,inputs,expected=prepare(rng,lut.LOADS[name],table)
                    payloads=list(fixtures.inputs(ns))[:6]
                    require(''.join(p.request_id for p in payloads)==KEYS)
                    messages=[message(request_id=p.request_id,type='new_request',data=p) for p in payloads]
                    order='AB' if index%2 else 'BA'
                    pair=dict(group=group,index=index,order=order,inputs=inputs,expected=expected)
                    for key in order.lower():
                        pair[key]=engines[key].wave(messages,images,pins['binary'])
                    rows.append(pair)
    return dict(pins=pins,loads=loads),compiler


def report(doc,checked):
    lines=['# 自然结束的 CPU 查表负载下，短文本能否更早启动','',LIMITS,'',
           'A 共享 5 个准入名额，B 独立分配图片 4 个、文本 1 个。每组各 10 对，共 5 组。'
           '两类负载均要求至少 40 对缩短等待，且配对等待差中位数严格大于三倍中位绝对偏差（MAD）。',
           '',checked['reason'],'']
    if checked['verdict']=='undetermined' or not checked.get('loads'):
        return '\n'.join(lines)
    lines+=['## 各项时延中位数','',
            '|负载|组别|文本排队 μs|文本结果 μs|五图整批 μs|文本结果先于最早一图算完|到达时尚无图开始|到达时所有图已发布|',
            '|---|---|---:|---:|---:|---:|---:|---:|']
    for name,stats in checked['loads'].items():
        for arm in ('a','b'):
            view=stats[arm]
            none_started=sum(p[arm]['active']==0 and p[arm]['inflight']==5 and
                             next(e[3] for e in p[arm]['events'] if e[0]=='put' and e[2]=='w')<
                             min(e[3] for e in p[arm]['events'] if e[0]=='start' and e[1]=='image')
                             for p in doc['loads'][name])
            lines.append(f"|{name}|{arm.upper()}|{view['wait_ns']/1000:.2f}|{view['result_ns']/1000:.2f}|"
                         f"{view['batch_ns']/1000:.2f}|{view['early']}/50|{none_started}/50|{view['zero_inflight']}/50|")
    lines+=['','|负载|排队时延缩短|文本结果时延缩短|整批图片时延缩短|','|---|---:|---:|---:|']
    for name,stats in checked['loads'].items():
        changes=[f"{1-stats['b'][k]/stats['a'][k]:+.2%}" for k in ('wait_ns','result_ns','batch_ns')]
        lines.append('|'+name+'|'+'|'.join(changes)+'|')
    lines+=['','百分比按两组中位数计算，负值表示时延增加。']
    lines+=['','排队从文本写入调度队列计到其开始计算，结果计到写入输出队列。整批从第一图入队计到五图全部发布。'
            '图像在途包括已入队但尚未开始计算的任务。无阻塞样本全部保留。','','## 配对结果','',
            '|负载|等待缩短对数|等待差中位数 μs|三倍 MAD μs|各组缩短对数|达标|','|---|---:|---:|---:|---|---|']
    for name,stats in checked['loads'].items():
        wins='、'.join(str(x['wins']) for x in stats['groups'])
        lines.append(f"|{name}|{stats['wins']}/50|{stats['delta_ns']/1000:.2f}|"
                     f"{3*stats['mad_ns']/1000:.2f}|{wins}|{'是' if stats['passed'] else '否'}|")
    lines+=['','等待差按每对 A 减 B 计算，正值表示独立准入缩短等待。'
            '两列中位数的差与逐对差值的中位数可能不同。','']
    return '\n'.join(lines)


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc,compiler=collect(fixtures.ROOT,out)
        checked=verify(doc)
        (out/'natural.md').write_text(report(doc,checked))
        doc.update(compiler=compiler,decision=checked['reason'],
                   next='复核两类负载的调度等待、线程启动和整批图片代价，实机核对服务指标。')
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='自然混跑证据不足。',next='核实固定输入、编译器和事件完整性。')
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
