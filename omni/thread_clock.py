"""Split image-stage wall time into worker CPU time and the residual."""
import argparse
import json
from pathlib import Path

if __package__:
    from .image_call import inputs, analyze as validate_waves, LABELS, ROOT
else:
    from image_call import inputs, analyze as validate_waves, LABELS, ROOT

LIMITS=('历史图文混跑，每组八轮，每轮四图，跨组裁剪不同。差额可能涉及调度、阻塞和其他线程执行。'
        '仅测整个预处理阶段，不能据此断言图像函数内部等待、设备争用、总 CPU 用量或鲲鹏亲和。')
DECISIONS={'supported':'NPU 组预处理时延增加，墙钟差额增量大于当前线程 CPU 时间增量。',
           'refuted':'NPU 组预处理时延增加，墙钟差额增量未超过当前线程 CPU 时间增量。',
           'no_increase':'NPU 组预处理时延没有增加，前提不成立。',
           'undetermined':'原始计时、任务覆盖或源码摘要未通过核对，证据不足。'}


def classify(change):
    wall,cpu,gap=change
    if wall<=0:
        return 'no_increase'
    return 'supported' if gap>cpu else 'refuted'


def analyze(raw,stages):
    # Reuse the recorded checks for routes, tiles, concurrent workers and coverage.
    baseline=validate_waves(raw,stages)
    points={}
    for line in stages.splitlines():
        wall,cpu,pid,tid,rid,stage,mark=line.split()
        if stage=='preprocessing' and mark in ('preprocess_start','preprocess_end'):
            points[rid,mark]=(int(wall),int(cpu),int(pid),int(tid))
    history={}
    samples={k:[None]*8 for k in LABELS}
    for wave in map(json.loads,raw.splitlines()):
        tag,n=wave['tag'],wave['n']
        if tag=='T' or n<0:
            continue
        batch=[]
        for image in wave['rows'][2:]:
            rid=image['rid']
            a,u,pid,tid=points[rid,'preprocess_start']
            b,v,p2,t2=points[rid,'preprocess_end']
            prev_wall,prev_cpu=history.get((pid,tid),(-1,0))
            if (pid,tid)!=(p2,t2) or min(pid,tid)<=0 or a<=prev_wall or u<prev_cpu:
                raise ValueError('worker identity or clock reset')
            wall,cpu=b-a,v-u
            if not 0<cpu<=wall:
                raise ValueError('invalid worker clock interval')
            history[pid,tid]=(b,v)
            batch.append([wall,cpu,wall-cpu])
        samples[tag][n]=batch
    rounds={tag:[[sum(col) for col in zip(*batch)] for batch in waves] for tag,waves in samples.items()}
    totals={tag:[sum(col) for col in zip(*rows)] for tag,rows in rounds.items()}
    if any(totals[k][0]!=baseline['totals'][k][0] for k in LABELS):
        raise ValueError('stage discrepancy')
    delta={k:[x-y for x,y in zip(t,totals['N'])] for k,t in totals.items()}
    return dict(samples=samples,rounds=rounds,totals=totals,delta=delta,verdict=classify(delta['E']))


def render(doc):
    text=['# 图文混跑中的预处理线程计时','',doc['decision'],'',LIMITS]
    if doc['verdict']=='undetermined':
        return '\n'.join(text)
    text+=['','预处理开始和结束分别先读单调时钟、再读当前线程 CPU 时钟。两次读数有间隔。按图计算各自起止差，墙钟时长减去线程 CPU 时间得到差额。每轮先求四图均值，再按八轮等权。所有差值均相对原版八轮均值，正值表示增加，单位为 ms。','',
           '|路径|墙钟|线程 CPU|差额|墙钟变化|线程 CPU 变化|差额变化|','|---|---:|---:|---:|---:|---:|---:|']
    def cells(nums):
        return '|'.join(f'{x/32e6:.4f}' for x in nums)
    for k,label in LABELS.items():
        text.append(f"|{label}|"+cells(doc['totals'][k]+doc['delta'][k])+'|')
    text+=['','## 逐轮复核','','NPU 组墙钟增加且差额增量小于或等于线程 CPU 增量时记为反例。若墙钟没有增加则单列。判定采用组均值。','',
           '|路径|轮次|墙钟|线程 CPU|差额|墙钟变化|线程 CPU 变化|差额变化|NPU 组判定|',
           '|---|---:|---:|---:|---:|---:|---:|---:|---|']
    for k,label in LABELS.items():
        for n,row in enumerate(doc['rounds'][k],1):
            values=[8*x for x in row]
            change=[x-y for x,y in zip(values,doc['totals']['N'])]
            flag={'refuted':'反例','no_increase':'前提不成立','supported':'支持'}[classify(change)] if k=='E' else '—'
            text.append(f'|{label}|{n}|'+cells(values+change)+f'|{flag}|')
    return '\n'.join(text+['',doc['next'],''])


def run(out):
    try:
        doc=analyze(*inputs(ROOT.parent/'tests/omni_gil/size16',ROOT/'archive/1216-omni/source.json'))
    except (OSError,KeyError,ValueError,TypeError,IndexError):
        doc=dict(verdict='undetermined')
    doc.update(decision=DECISIONS[doc['verdict']],limits=LIMITS,
               next='固定输入和到达次序，加请求标识及函数内双时钟，分开核查上传、同步与工作线程调度。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))
    (out/'thread_clock.md').write_text(render(doc))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    run(p.parse_args().out)
