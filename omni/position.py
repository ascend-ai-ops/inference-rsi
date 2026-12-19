"""A/A order diagnostic for the pinned natural five-image CPU benchmark."""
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
from omni.capacity import require
from omni.position_check import verify


SEED=710512
HISTORY={
    'r20261219-232632-f73ecc':'d573a77eede7d6142bfbab501d1c22bee73f94dc467e34069cfe726db48c2c3b',
    'r20261219-233941-cf2839':'7d0db15a93203174f889f5a58b573e3eea0249d554b3a96485c017d4a3c078dd',
}
HARNESS='357f52abf1d0aa1bf71131b841ddbcbd743580b7dc4859d4ed8cfb9b7a80e0a2'
LIMITS=('普通 ARM64 合成混跑，五图后立即提交短文本。A 和 A′ 调度器配置相同，各有两个调度线程，'
        '复用同一图 4 文 1 工作池和同一四路展开 C 查表函数，均独立准入图 4 文 1。'
        '本轮只检验执行顺序，不确定成因，未测模型 TTFT、鲲鹏或昇腾。')


def old_inputs(db):
    seen=set()
    for run,pin in HISTORY.items():
        data=(db/run/'result.json').read_bytes()
        require(lut.sha(data)==pin)
        record=json.loads(data)
        require(record['compiler']['seed']!=SEED)
        seen.update(d for rows in record['loads'].values() for p in rows for d in p['inputs'].values())
    require(len(seen)==1000)
    return seen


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
            require({k:s.max_concurrency for k,s in engine.queues.items()}=={'image':4,'text':1})
            engines[label]=engine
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
                    # wave resets the output, submits once, drains and verifies.
                    # Both labels share exactly the same input and output storage.
                    for label in order.lower():
                        pair[label]=engines[label].wave(messages,images,pins['binary'])
                    rows.append(pair)
    return dict(pins=pins,loads=loads,compiler=compiler,history=HISTORY,harness=HARNESS)


def report(checked):
    lines=['# 相同配置下，先后执行能否改变测量结果','',LIMITS,'',checked['reason'],'',
           '七图块是主检验。共 50 对，先执行者整批用时更短须至少 40 对，两种标签顺序分别至少 20 对，'
           '且后执行减先执行的配对差中位数为正。224 小图只作参照。','',
           '|负载|先执行整批更短|A 先时|A′ 先时|整批配对差中位数 μs|先执行文本等待更短|按标签 A 整批更短|',
           '|---|---:|---:|---:|---:|---:|---:|']
    for name,s in checked['loads'].items():
        lines.append(f"|{name}|{s['wins']}/50|{s['orders']['AB']['wins']}/25|{s['orders']['BA']['wins']}/25|"
                     f"{s['delta_ns']/1000:.2f}|{s['text_wins']}/50|{s['label_wins']}/50|")
    lines+=['','## 按位置与标签分别复算','',
            '整批用时从第一图入队计至五图全部发布。文本排队从文本入队计至开始计算。'
            '第五图派发及开始相对第一图入队。时间均取中位数。'
            '在途图包括已入队但尚未开始计算的图片。两项图数均在文本入队时记录。','',
            '|负载|分组|五图整批 μs|文本排队 μs|第五图派发 μs|第五图开始 μs|在途图数及轮次|计算中图数及轮次|',
            '|---|---|---:|---:|---:|---:|---|---|']
    for name,s in checked['loads'].items():
        for key,label in [('first','先执行'),('second','后执行'),('a','A'),('b','A′')]:
            row=s[key]
            def hist(field):
                return '、'.join(f'{n} 张 {count} 轮' for n,count in sorted(row[field].items()))
            lines.append(f"|{name}|{label}|{row['batch_ns']/1000:.2f}|{row['wait_ns']/1000:.2f}|"
                         f"{row['fifth_dispatch_ns']/1000:.2f}|{row['fifth_start_ns']/1000:.2f}|"
                         f"{hist('inflight_hist')}|{hist('active_hist')}|")
    lines+=['','两次执行复用输入和输出缓冲，每次先重置输出，结束后核对摘要、调用次数及越界标记。'
            '两次之间保留原测量框架的完整结果校验。本轮不重新评估已否证的图片准入上限 5。','']
    return '\n'.join(lines)


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=collect(queued_cancel.ROOT,out)
    except Exception as exc:
        doc=dict(blocker=type(exc).__name__,decision='A/A 证据不足。',next='核对环境和历史输入指纹。')
    else:
        checked=verify(doc)
        doc.update(decision=checked['reason'],next='复核执行位置对历史对照可比性的影响，保留旧结论和反例。')
        if checked.get('loads'):
            (out/'position.md').write_text(report(checked))
    doc.update(limits=LIMITS)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
