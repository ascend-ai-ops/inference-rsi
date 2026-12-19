"""One extra image admission slot with the same physical workers and drivers."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
import platform
import random
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import capacity, local_search as lut, natural, queued_cancel, segmented_text, text_route
from omni.ahead_check import verify
from omni.capacity import require


SEED=923771
PRIOR='r20261219-232632-f73ecc'
HISTORY='d573a77eede7d6142bfbab501d1c22bee73f94dc467e34069cfe726db48c2c3b'
HARNESS='357f52abf1d0aa1bf71131b841ddbcbd743580b7dc4859d4ed8cfb9b7a80e0a2'
LIMITS=('本机普通 ARM64 合成混跑。两臂独立准入，均为两个调度线程和同一个图 4 文 1 工作池。'
        'B 仅将图片准入从 4 提至 5，逻辑名额合计从 5 增至 6，可能多持有一个待执行任务，'
        '内存及取消代价未测。连续提交五图再提交短文本，不等待图片启动。未测模型 TTFT、鲲鹏或昇腾。')


def schedule(scheduler,slots):
    def factory(compute,*,max_concurrency):
        require(max_concurrency in (4,1))
        return scheduler(compute,max_concurrency=slots if max_concurrency==4 else 1)
    return factory


def old_inputs(path):
    data=path.read_bytes()
    require(lut.sha(data)==HISTORY)
    prior=json.loads(data)
    values={h for rows in prior['loads'].values() for p in rows for h in p['inputs'].values()}
    require(prior['compiler']['seed']!=SEED and len(values)==500)
    return values


def collect(root,out):
    require(platform.machine().lower() in ('aarch64','arm64'))
    require(lut.sha(Path(natural.__file__).read_bytes())==HARNESS)
    history=old_inputs(root/'archive'/PRIOR/'result.json')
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
        for arm,limit in [('a',4),('b',5)]:
            engine=natural.Engine(schedule(scheduler,limit),pools,fn,True)
            stack.callback(engine.close)
            engines[arm]=engine
        for group in range(1,6):
            for name,rows in loads.items():
                for index in range(1,11):
                    images,inputs,expected=natural.prepare(rng,lut.LOADS[name],table)
                    require(history.isdisjoint(inputs.values()))
                    payloads=list(queued_cancel.inputs(ns))[:6]
                    require(''.join(p.request_id for p in payloads)==natural.KEYS)
                    messages=[message(request_id=p.request_id,type='new_request',data=p) for p in payloads]
                    order='AB' if index%2 else 'BA'
                    pair=dict(group=group,index=index,order=order,inputs=inputs,expected=expected)
                    for arm in order.lower():
                        pair[arm]=engines[arm].wave(messages,images,pins['binary'])
                    rows.append(pair)
    return dict(pins=pins,loads=loads,compiler=compiler,history=HISTORY,harness=HARNESS)


def report(checked):
    lines=['# 提前派发第五图能否缩短五图整批时延','',LIMITS,'',checked['reason'],'',
           'A 为图 4 文 1 准入，B 为图 5 文 1 准入。各尺寸固定 50 对，分 5 组交替运行。'
           '整批从第一图入队计至五图全部发布，文本排队从入队计至开始计算。','',
           '|负载|整批 A μs|整批 B μs|整批缩短|文本排队 A μs|文本排队 B μs|文本排队缩短|整批缩短对数|差值中位数 μs|三倍 MAD μs|联合达标|',
           '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|']
    for name,row in checked['loads'].items():
        def compare(k):
            a,b=row['a'][k],row['b'][k]
            return f'{a/1000:.2f}|{b/1000:.2f}|{1-b/a:+.2%}'
        lines.append(f"|{name}|{compare('batch_ns')}|{compare('wait_ns')}|{row['wins']}/50|"
                     f"{row['delta_ns']/1000:.2f}|{3*row['mad_ns']/1000:.2f}|{'是' if row['passed'] else '否'}|")
    lines+=['','百分比按 A、B 各自中位数计算，负值表示时延增加。整批差值为逐对 A 减 B。'
            '每种负载均须至少 40 对整批缩短，差值中位数严格大于三倍中位绝对偏差，且文本等待中位数不增加。','',
            '## 按执行顺序复核','','|负载|顺序|整批缩短对数|整批差中位数 μs|三倍 MAD μs|文本排队 A μs|文本排队 B μs|',
            '|---|---|---:|---:|---:|---:|---:|']
    for name,row in checked['loads'].items():
        for order,part in row['orders'].items():
            lines.append(f"|{name}|{order}|{part['wins']}/25|{part['delta_ns']/1000:.2f}|"
                         f"{3*part['mad_ns']/1000:.2f}|{part['a']['wait_ns']/1000:.2f}|{part['b']['wait_ns']/1000:.2f}|")
    lines+=['','## 第五图的派发与开始','',
            '三个时间点以第一图入队为零点，分别取中位数。提前次数逐轮对照最先算完图片的时间。'
            '在途包含已入队、尚未发布的图片。','','|负载|组别|派发 μs|开始 μs|最早一图算完 μs|提前派发|提前开始|文本入队时在途图数及轮数|',
            '|---|---|---:|---:|---:|---:|---:|---|']
    for name,row in checked['loads'].items():
        for k in ('a','b'):
            x=row[k]
            hist='、'.join(f'{v} 张 {n} 轮' for v,n in sorted(x['inflight_hist'].items()))
            lines.append(f"|{name}|{k.upper()}|{x['fifth_dispatch_ns']/1000:.2f}|{x['fifth_start_ns']/1000:.2f}|"
                         f"{x['first_done_ns']/1000:.2f}|{x['dispatch_early']}/50|{x['start_early']}/50|{hist}|")
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(queued_cancel.ROOT,out)
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='预提交实验缺必要证据。',next='检查固定源码、编译产物及事件。')
    else:
        checked=verify(doc)
        doc.update(decision=checked['reason'],next='复核执行顺序、第五图排队及文本等待的代价。')
        if checked.get('loads'):
            (out/'ahead.md').write_text(report(checked))
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
