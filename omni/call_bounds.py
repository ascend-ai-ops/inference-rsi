"""Conditional bounds for wall time minus worker CPU inside a nested image call."""
import argparse
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path

if __package__:
    from .thread_clock import inputs, analyze as clocks, LABELS, ROOT
else:
    from thread_clock import inputs, analyze as clocks, LABELS, ROOT

LIMITS=('历史四图混跑，每组八轮，输入裁剪不同。仅在每图一次同步调用、同一工作线程、时钟有效的假设下成立。'
        '调用日志缺请求标识、线程号和内部线程计时。边界为条件推导，不能据此判定设备等待、资源竞争、TTFT 或鲲鹏收益。')
DECISIONS={'supported':'在上述假设下，调用外的时段无法解释全部差额增量。',
           'refuted':'存在可行分配使调用内差额增量不为正，无法断定必然增加。',
           'undetermined':'源码、时钟、覆盖或嵌套校验失败，证据不足。'}


def possibilities(windows,calls):
    """Each tuple in windows holds start, end and full-stage thread CPU time."""
    if len(windows)!=4 or len(calls)!=4:
        raise ValueError('incomplete wave')
    choices=[]
    for order in permutations(calls):
        low=high=0
        for (start,end,t),(a,b) in zip(windows,order):
            p,c=end-start,b-a
            if not (start<=a<b<=end and 0<=t<=p):
                break
            # CPU inside the call cannot exceed its length or the entire worker
            # budget. The outside interval can contain at most p-c CPU time.
            min_cpu=max(0,t-(p-c))
            max_cpu=min(t,c)
            low+=c-max_cpu
            high+=c-min_cpu
        else:
            choices.append([low,high])
    if not choices:
        raise ValueError('no complete matching')
    return sorted(choices)


def analyze(raw,stages):
    timing=clocks(raw,stages)
    starts={}
    for line in stages.splitlines():
        fields=line.split()
        if fields[5:]==['preprocessing','preprocess_start']:
            starts[fields[4]]=int(fields[0])
    options={k:[None]*8 for k in LABELS}
    for w in map(json.loads,raw.splitlines()):
        k,n=w['tag'],w['n']
        if n<0 or k=='T':
            continue
        windows=[]
        for image,(wall,cpu,_) in zip(w['rows'][2:],timing['samples'][k][n]):
            s=starts[image['rid']]
            windows.append((s,s+wall,cpu))
        options[k][n]=possibilities(windows,[(e['start'],e['end']) for e in w['events']])
    totals={}
    for k,waves in options.items():
        totals[k]=[sum(min(lo for lo,hi in choices) for choices in waves),
                   sum(max(hi for lo,hi in choices) for choices in waves)]
    lo,hi=totals['N']
    delta={k:[totals[k][0]-hi,totals[k][1]-lo] for k in 'AE'}
    dw,dc,dg=timing['delta']['E']
    previous=[]
    for n,row in enumerate(timing['rounds']['E'],1):
        d,t,g=[8*x-y for x,y in zip(row,timing['totals']['N'])]
        if d>0 and g<=t:
            previous.append(n)
    return dict(options=options,totals=totals,delta=delta,stage_exceptions=previous,
                stage_gap_change=dg,verdict='supported' if delta['E'][0]>0 else 'refuted')


def render(doc):
    lines=['# 图像调用内的墙钟差额能否保持不变','',LIMITS,'',doc['decision']]
    if doc['verdict']=='undetermined':
        return '\n'.join(lines+['',doc['next']])
    lower=doc['delta']['E'][0]
    lines+=['',f"相对 CPU 原版，NPU 查表与重排的整段差额每图增加 {doc['stage_gap_change']/32e6:.4f} ms。"
            f"在所有合法分配中，调用内差额变化的下界为 {lower/32e6:.4f} ms。",'',
            '预处理墙钟时长为 P，同一线程的 CPU 时间为 T，图像调用墙钟时长为 C。预处理差额为 P−T。'
            '调用外最多容纳 P−C 的 CPU 时间，因此调用内 CPU 时间介于 max(0, T−P+C) 与 min(T, C) 之间。'
            'C 减去这两个端点分别给出调用内差额的最大值和最小值。','',
            '每轮枚举四个调用的所有分配，要求各自完整落在不同图片的预处理区间内。'
            '各轮独立取极值，四图求均值后八轮等权。增量下界取本组最小值减原版最大值，上界反向取值。单位为 ms。','',
            '|路径|调用内差额下界|上界|相对原版增量下界|上界|','|---|---:|---:|---:|---:|']
    def cells(values,scale):
        return '|'.join(f'{v/scale:.4f}' for v in values)
    for k,name in LABELS.items():
        change=cells(doc['delta'][k],32e6) if k!='N' else '—|—'
        lines.append(f"|{name}|{cells(doc['totals'][k],32e6)}|{change}|")
    lines+=['','## 逐轮核对','',
            '逐轮增量下界以原版八轮组均上界为参照。原版各轮仅展示本轮范围。'
            '末列单列上一轮整段差额增量未超过线程 CPU 增量的反例，两项判据分别核算。','',
            '|路径|轮次|合法匹配数|下界|上界|增量下界|本轮允许不增加|整段反例|',
            '|---|---:|---:|---:|---:|---:|---|---|']
    for k,name in LABELS.items():
        for n,choices in enumerate(doc['options'][k],1):
            bounds=[min(x for x,y in choices),max(y for x,y in choices)]
            diff=8*bounds[0]-doc['totals']['N'][1]
            inc=f'{diff/32e6:.4f}' if k!='N' else '—'
            possible=('是' if diff<=0 else '否') if k!='N' else '—'
            old='是' if k=='E' and n in doc['stage_exceptions'] else '—'
            lines.append(f'|{name}|{n}|{len(choices)}|{cells(bounds,4e6)}|{inc}|{possible}|{old}|')
    lines+=['','## 可验证范围','',
            '原档中的调用包装直接执行图像函数，计时包含返回检查及打开日志文件。'
            '预处理两端记录同一线程的单调时钟和 CPU 时钟，读数有先后。'
            '混跑日志、包装和路径源码核对归档摘要，计时器单独核对 code.sha。'
            '历史上层调度器与模型处理器的完整版本无法核实，区间包含也不能证明调用运行在该线程。'
            '若发生跨线程派发、嵌套不成立或时钟失真，该边界无效。','',doc['next'],'']
    return '\n'.join(lines)


def run(out):
    base=ROOT.parent/'tests/omni_gil/size16'
    manifest=ROOT/'archive/1216-omni/source.json'
    try:
        hashes=json.loads(manifest.read_text())
        for key in ('A/norm_live.py','A/adapter.py','E/affinity14.py'):
            if sha256((base/key).read_bytes()).hexdigest()!=hashes[key]:
                raise ValueError('source mismatch')
        doc=analyze(*inputs(base,manifest))
    except (ValueError,OSError,KeyError,TypeError,IndexError):
        doc=dict(verdict='undetermined')
    doc.update(limits=LIMITS,decision=DECISIONS[doc['verdict']],
               next='待上机固定同一输入，在图像调用两端记录请求、进程、线程与双时钟，检验嵌套假设。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))
    (out/'call_bounds.md').write_text(render(doc))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    run(p.parse_args().out)
