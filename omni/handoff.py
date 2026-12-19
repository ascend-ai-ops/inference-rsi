"""Split observed dispatch-to-start waits without moving any timestamps."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
LABELS={'N':'CPU 原版','A':'CPU 查表','E':'NPU 查表与重排'}
LIMITS=('复算历史四图混跑，每组八轮，使用原派发时间。图片结束指预处理结束标记。'
        '交接残差可能包含其他工作，不能视作纯调度开销。各组图片裁剪不同，不能据此推断因果、设备争用或服务加速。')


def interval(rows,events):
    if len(rows)!=6 or len({r['rid'] for r in rows})!=6:
        raise ValueError('ambiguous wave')
    def event(row,key):
        (record,)=events[row['rid'],key]
        t,_=record
        if not row['start']<=t<=row['end']:
            raise ValueError('event outside request')
        return record
    d,_=event(rows[1],'stage_dispatch')
    s,worker=event(rows[1],'preprocess_start')
    ends={}
    for image in rows[2:]:
        begin,w=event(image,'preprocess_start')
        end,w2=event(image,'preprocess_end')
        if w!=w2 or w in ends or not begin<=d<=end:
            raise ValueError('ambiguous image worker')
        ends[w]=end
    first=min(ends.values())
    reused=ends[worker]
    if not d<=first<=reused<=s:
        raise ValueError('invalid ordering')
    return dict(first_ns=first-d,wait_ns=s-d,q_ns=s-max(d,first),
                h_ns=max(d,reused)-max(d,first),residual_ns=s-reused)


def classify(groups):
    valid=[g for g in groups.values() if g is not None and g['q_ns']>0]
    if any(2*g['h_ns']<=g['q_ns'] for g in valid):
        return 'refuted'
    return 'supported' if len(valid)==3 else 'undetermined'


def analyze(raw,stages):
    events=defaultdict(list)
    for line in stages.splitlines():
        fields=line.split()
        if len(fields)==7 and fields[5]=='preprocessing':
            t,_,pid,tid,rid,_,name=fields
            events[rid,name].append((int(t),(int(pid),int(tid))))
    batches=defaultdict(list)
    for wave in map(json.loads,raw.splitlines()):
        if wave['tag'] in LABELS and wave['n']>=0:
            batches[wave['tag']].append(wave)
    groups={}
    for label in LABELS:
        waves=sorted(batches[label],key=lambda w:w['n'])
        try:
            if [w['n'] for w in waves]!=list(range(8)):
                raise ValueError('missing or duplicate round')
            records=[interval(w['rows'],events) for w in waves]
            totals={k:sum(x[k] for x in records) for k in records[0]}
            q,h=totals['q_ns'],totals['h_ns']
            groups[label]=dict(totals,rounds=records,share_pct=100*h/q if q else None,
                               earliest=sum(x['h_ns']==0 for x in records))
        except (ValueError,KeyError,IndexError,TypeError):
            groups[label]=None
    return dict(groups=groups,verdict=classify(groups))


def render(result):
    lines=['# 四图混跑中的短文本等待','',LIMITS,'',
           'D 为短文本派发，F 为最早的图片结束，R 为短文本实际复用线程的图片结束，S 为短文本开始。'
           '时间顺序为 D ≤ F ≤ R ≤ S。同刻均计为最早。Q 为 S−F，H 为 R−F，残差为 S−R。','',
           '|路径|总等待均值 ms|派发至首图结束均值 ms|Q 均值 ms|H 合计 ns|Q 合计 ns|H/Q|残差均值 ms|复用最早线程|',
           '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for tag,name in LABELS.items():
        g=result['groups'][tag]
        if not g or not g['q_ns']:
            lines.append(f'|{name}|不可判|—|—|—|—|—|—|—|')
            continue
        lines.append(f"|{name}|{g['wait_ns']/8e6:.4f}|{g['first_ns']/8e6:.4f}|{g['q_ns']/8e6:.4f}|"
                     f"{g['h_ns']}|{g['q_ns']}|{g['share_pct']:.4f}%|{g['residual_ns']/8e6:.4f}|{g['earliest']}/8|")
    lines+=['','比例按八轮累计时长计算。任一有效组不超过 50% 即否证三组均超过一半的假设。'
            '若存在不可判的组且其余组没有反例，则证据不足。', '',result['decision'],'',result['next']]
    return '\n'.join(lines)+'\n'


def run(out):
    src=ROOT.parent/'tests/omni_gil/size16/E'
    files={k:(src/k).read_bytes() for k in ('mixed.raw','mixed.stages')}
    expected=json.loads((ROOT/'archive/1216-omni/source.json').read_text())
    if any(hashlib.sha256(v).hexdigest()!=expected['E/'+k] for k,v in files.items()):
        raise ValueError('historical evidence drift')
    result=analyze(files['mixed.raw'].decode(),files['mixed.stages'].decode())
    conclusions={'supported':'三组的 H/Q 均超过一半。','refuted':'至少一组的 H/Q 不超过一半。',
                 'undetermined':'证据不足，无法判定三组是否均超过一半。'}
    result.update(decision=conclusions[result['verdict']],limits=LIMITS,
                  next='核实最早图片结束前的等待如何随上传粒度变化。保持原版和 CPU 查表对照，另行验证设备端分段。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    (out/'handoff.md').write_text(render(result))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
