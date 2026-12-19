"""Per-wave image durations with and without the earliest completion."""
import argparse
from collections import defaultdict
import hashlib
from itertools import product
import json
from pathlib import Path

if __package__:
    from .handoff import interval, LABELS
else:
    from handoff import interval, LABELS

ROOT=Path(__file__).resolve().parents[1]
LIMITS=('历史四图混跑，每组八轮。以轮为单位，每图计预处理起止之间的主机墙钟时长，'
        '可能包含设备等待。不同组同一轮号的输入不一定相同。并发时长不能相加当作 CPU 用时或请求时延。'
        '不得据此推断设备争用、TTFT 收益或鲲鹏亲和。')
DECISIONS={'supported':'相对原版，NPU 路径四图均值和去掉最先结束图片后的三图均值均增加。',
           'refuted':'至少一项均值未在所有合法剔除方案下增加。',
           'undetermined':'原始摘要、图片任务或并发时序校验失败，证据不足。'}


def summarize(rounds):
    # Enumerate choices within each group. The extremal between-group differences
    # then cover the Cartesian product without materializing every pair of groups.
    options=[row['kept_ns'] for row in rounds]
    totals=[sum(choice) for choice in product(*options)]
    return dict(rounds=rounds,choices=len(totals),four_ns=sum(sum(r['durations_ns']) for r in rounds),
                three_ns=[min(totals),max(totals)])


def analyze(raw,stages):
    events=defaultdict(list)
    for line in stages.splitlines():
        p=line.split()
        if len(p)==7 and p[5]=='preprocessing':
            events[p[4],p[6]].append((int(p[0]),(int(p[2]),int(p[3]))))
    by_tag={k:{} for k in LABELS}
    seen=set()
    for wave in map(json.loads,raw.splitlines()):
        tag,n=wave['tag'],wave['n']
        if tag not in by_tag or n<0:
            continue
        rows=wave['rows']
        interval(rows,events)
        ids=[r['rid'] for r in rows]
        if seen.intersection(ids) or n in by_tag[tag]:
            raise ValueError('duplicate task or round')
        seen.update(ids)
        ids=ids[2:]
        starts=[events[key,'preprocess_start'][0][0] for key in ids]
        ends=[events[key,'preprocess_end'][0][0] for key in ids]
        if max(starts)>=min(ends):
            raise ValueError('no common overlap')
        lengths=[end-start for start,end in zip(starts,ends)]
        drop=[i for i,end in enumerate(ends) if end==min(ends)]
        by_tag[tag][n]=dict(durations_ns=lengths,earliest=drop,
                             kept_ns=[sum(lengths)-lengths[i] for i in drop])
    groups={}
    for tag,rounds in by_tag.items():
        if set(rounds)!=set(range(8)):
            raise ValueError('need eight rounds')
        groups[tag]=summarize([rounds[i] for i in range(8)])
    n,e=groups['N'],groups['E']
    ok=e['four_ns']>n['four_ns'] and e['three_ns'][0]>n['three_ns'][1]
    return dict(groups=groups,verdict='supported' if ok else 'refuted')


def span(bounds,divisor):
    lo,hi=bounds
    return f'{lo/divisor:.4f}' if lo==hi else f'[{lo/divisor:.4f}, {hi/divisor:.4f}]'


def render(doc):
    lines=['# 混跑中四张图片的预处理时长','',doc['decision'],'',LIMITS]
    if doc['verdict']=='undetermined':
        return '\n'.join(lines)
    control=doc['groups']['N']
    low,high=control['three_ns']
    lines+=['','每轮先求四图平均，再去掉最先结束的一张求其余三图平均。按结束时刻选择，即使它并非耗时最短的一张。并列时逐一剔除，区间表示全部合法选择的范围。单位为 ms。','',
            '|路径|四图均值|相对原版变化|三图均值|相对原版变化|剔除方案数|',
            '|---|---:|---:|---:|---:|---:|']
    for tag,g in doc['groups'].items():
        a,b=g['three_ns']
        difference=[a-high,b-low] if tag!='N' else [0,0]
        lines.append(f"|{LABELS[tag]}|{g['four_ns']/32e6:.4f}|{(g['four_ns']-control['four_ns'])/32e6:.4f}|"
                     f"{span([a,b],24e6)}|{span(difference,24e6)}|{g['choices']}|")
    lines+=['','## 逐轮核对','',
            '差值以原版对应指标的八轮均值为基准。NPU 组任一差值可为非正时标记反例，整体判据使用八轮均值。','',
            '|路径|轮次|四图均值|差值|三图均值|差值|反例|','|---|---:|---:|---:|---:|---:|---|']
    for tag,g in doc['groups'].items():
        for i,row in enumerate(g['rounds'],1):
            total=sum(row['durations_ns'])
            a,b=min(row['kept_ns']),max(row['kept_ns'])
            d4=8*total-control['four_ns']
            d3=[8*a-high,8*b-low]
            if tag=='N':
                d3=[7*a-(high-b),7*b-(low-a)]
            flag='是' if tag=='E' and (d4<=0 or d3[0]<=0) else '—'
            lines.append(f'|{LABELS[tag]}|{i}|{total/4e6:.4f}|{d4/32e6:.4f}|'
                         f'{span([a,b],3e6)}|{span(d3,24e6)}|{flag}|')
    return '\n'.join(lines+['',doc['next'],''])


def run(out):
    try:
        src=ROOT.parent/'tests/omni_gil/size16/E'
        files={k:(src/k).read_bytes() for k in ('mixed.raw','mixed.stages')}
        hashes=json.loads((ROOT/'archive/1216-omni/source.json').read_text())
        if any(hashlib.sha256(v).hexdigest()!=hashes['E/'+k] for k,v in files.items()):
            raise ValueError('archive mismatch')
        doc=analyze(files['mixed.raw'].decode(),files['mixed.stages'].decode())
    except (OSError,ValueError,KeyError,IndexError,TypeError):
        doc=dict(verdict='undetermined')
    doc.update(decision=DECISIONS[doc['verdict']],limits=LIMITS,
               next='保留原版，待设备可用时固定图像与到达次序，隔离逐块和合并上传。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))
    (out/'wave_images.md').write_text(render(doc))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
