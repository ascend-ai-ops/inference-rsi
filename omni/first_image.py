"""Decompose the observed wait for the first completing image, without replay shifts."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

if __package__:
    from .handoff import interval, LABELS
else:
    from handoff import interval, LABELS

ROOT=Path(__file__).resolve().parents[1]
LIMITS=('历史四图混跑，保持短文本原派发时间。图片时长指预处理开始到结束的主机时间，'
        '可能包含设备等待。各组裁剪不同，最先结束的图片也可能不同。只作时间分解，'
        '不据此判断 CPU 或 NPU 资源竞争、鲲鹏亲和或 TTFT 收益。')
DECISIONS={'supported':'NPU 路径相对原版的首图等待增量中，图片处理区间增长项超过一半。',
           'refuted':'图片处理区间增长项未超过首图等待增量的一半。',
           'no_increase':'首图等待没有增加，不计算贡献比例。',
           'undetermined':'原始时序、指纹或同一图片的起止标记无法核实，证据不足。'}


def split(rows,events):
    # Validate all four identities, bounds and text reuse before selecting the winner.
    wait=interval(rows,events)['first_ns']
    d=events[rows[1]['rid'],'stage_dispatch'][0][0]
    starts=[events[r['rid'],'preprocess_start'][0][0] for r in rows[2:]
            if events[r['rid'],'preprocess_end'][0][0]==d+wait]
    if len(set(starts))!=1:
        raise ValueError('tied earliest images have different starts')
    b=starts[0]
    f=d+wait
    if not b<=d<=f or wait!=(f-b)-(d-b):
        raise ValueError('invalid phase')
    return dict(duration_ns=f-b,elapsed_ns=d-b,wait_ns=wait,winners=len(starts))


def contrast(group,control):
    total=group['wait_ns']-control['wait_ns']
    processing=group['duration_ns']-control['duration_ns']
    phase=control['elapsed_ns']-group['elapsed_ns']
    if total!=processing+phase:
        raise ValueError('decomposition mismatch')
    return dict(t_ns=total,p_ns=processing,s_ns=phase,
                share_pct=100*processing/total if total>0 else None)


def analyze(raw,stages):
    events=defaultdict(list)
    for line in stages.splitlines():
        p=line.split()
        if len(p)==7 and p[5]=='preprocessing':
            events[p[4],p[6]].append((int(p[0]),(int(p[2]),int(p[3]))))
    groups={tag:{} for tag in LABELS}
    for wave in map(json.loads,raw.splitlines()):
        tag,n=wave['tag'],wave['n']
        if tag not in groups or n<0:
            continue
        if n in groups[tag]:
            raise ValueError('duplicate round')
        groups[tag][n]=split(wave['rows'],events)
    for tag,by_round in groups.items():
        if set(by_round)!=set(range(8)):
            raise ValueError('incomplete group')
        rounds=[by_round[n] for n in range(8)]
        sums={key:sum(r[key] for r in rounds) for key in ('duration_ns','elapsed_ns','wait_ns')}
        groups[tag]=dict(sums,rounds=rounds)
    deltas={tag:contrast(groups[tag],groups['N']) for tag in 'AE'}
    total,processing=deltas['E']['t_ns'],deltas['E']['p_ns']
    verdict='no_increase' if total<=0 else 'supported' if 2*processing>total else 'refuted'
    return dict(verdict=verdict,groups=groups,deltas=deltas)


def render(doc):
    lines=['# 最早完成图片的处理时长与短文本派发时间','',doc['decision'],'',LIMITS]
    if doc['verdict']=='undetermined':
        return '\n'.join(lines)
    lines+=['','每组八轮，单位为毫秒。选取最先结束的图片，并使用同一图片的开始时刻。若多图同时结束且开始时刻不同，则不下结论。','',
            '|路径|图片处理时长 F−B|图片开始至文本派发 D−B|文本派发至首图结束 F−D|',
            '|---|---:|---:|---:|']
    for k,g in doc['groups'].items():
        lines.append(f"|{LABELS[k]}|{g['duration_ns']/8e6:.4f}|{g['elapsed_ns']/8e6:.4f}|{g['wait_ns']/8e6:.4f}|")
    lines+=['','各项以组均值减去原版均值。派发项取相反数，短文本相对图片开始派发得越早，派发项越大。','',
            '|相对原版|等待变化 T|处理区间项 P|派发项 S|P/T|','|---|---:|---:|---:|---:|']
    for k,g in doc['deltas'].items():
        ratio='不适用' if g['share_pct'] is None else f"{g['share_pct']:.3f}%"
        lines.append(f"|{LABELS[k]}|{g['t_ns']/8e6:+.4f}|{g['p_ns']/8e6:+.4f}|{g['s_ns']/8e6:+.4f}|{ratio}|")
    lines+=['','T = P + S。原始数据按整数纳秒求和后再除以八。T 不为正时不计算占比。', '',doc['next']]
    return '\n'.join(lines)+'\n'


def run(out):
    try:
        src=ROOT.parent/'tests/omni_gil/size16/E'
        files={k:(src/k).read_bytes() for k in ('mixed.raw','mixed.stages')}
        expected=json.loads((ROOT/'archive/1216-omni/source.json').read_text())
        if any(hashlib.sha256(v).hexdigest()!=expected['E/'+k] for k,v in files.items()):
            raise ValueError('historical evidence drift')
        result=analyze(files['mixed.raw'].decode(),files['mixed.stages'].decode())
    except (OSError,ValueError,KeyError,TypeError,IndexError):
        result=dict(verdict='undetermined')
    result.update(decision=DECISIONS[result['verdict']],limits=LIMITS,
                  next='保留原版。检查四张图片各自的处理时长及最早结束图片的代表性，再设计同图同序的上传粒度对照。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    (out/'first_image.md').write_text(render(result))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
