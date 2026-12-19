"""Frozen four-worker dispatch replay. All arithmetic is in integer nanoseconds."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
J=60_000_000
LIMITS='固定图片起止，无额外任务或调度反馈。每组八轮配成十六个情景，P95 即情景最大值。仅分析图片线程等待下界，不推断生产尾延迟或 TTFT。'

def pair(d):
    return dict(signed_ns=d,control=[max(0,d)]*2,jitter=[max(0,d+J),max(0,d-J)])

def replay(raw,stages):
    stamps={}
    for line in stages.splitlines():
        fields=line.split()
        if len(fields)!=7 or fields[5]!='preprocessing':
            continue
        t,_,pid,tid,rid,_,name=fields
        if name not in ('preprocess_start','stage_dispatch','preprocess_end'):
            continue
        if (rid,name) in stamps:
            raise ValueError('duplicate timestamp')
        stamps[rid,name]=(int(t),(pid,tid))
    groups={k:{} for k in 'NAE'}
    for wave in map(json.loads,raw.splitlines()):
        tag,n=wave['tag'],wave['n']
        if tag=='T' or n<0:
            continue
        rows=wave['rows']
        if len(rows)!=6 or n in groups[tag]:
            raise ValueError('invalid wave')
        dispatch=stamps[rows[1]['rid'],'stage_dispatch'][0]
        starts=[stamps[r['rid'],'preprocess_start'] for r in rows[2:]]
        ends=[stamps[r['rid'],'preprocess_end'][0] for r in rows[2:]]
        if len({w for t,w in starts})!=4 or max(t for t,w in starts)>dispatch-76_000_000:
            raise ValueError('four workers must have started at least 76 ms earlier')
        if any(a[0]>b for a,b in zip(starts,ends)):
            raise ValueError('invalid interval')
        groups[tag][n]=pair(min(ends)-dispatch)
    result={}
    for tag,rows in groups.items():
        if set(rows)!=set(range(8)):
            raise ValueError('expected eight rounds')
        seq=[rows[i] for i in range(8)]
        doc={'pairs':seq,'crossings':sum(abs(r['signed_ns'])<J for r in seq)}
        for key in ('control','jitter'):
            ns=[v for r in seq for v in r[key]]
            doc[key]=dict(sum_ns=sum(ns),mean_ms=sum(ns)/16e6,max_ms=max(ns)/1e6)
        doc['delta_ns']=doc['jitter']['sum_ns']-doc['control']['sum_ns']
        result[tag]=doc
    return result

def run(out):
    d=ROOT.parent/'tests/omni_gil/size16/E'
    files={k:(d/k).read_bytes() for k in ('mixed.raw','mixed.stages')}
    manifest=json.loads((ROOT/'archive/1216-omni/source.json').read_text())
    if any(hashlib.sha256(v).hexdigest()!=manifest['E/'+k] for k,v in files.items()):
        raise ValueError('historical input drift')
    groups=replay(*(v.decode() for v in files.values()))
    supported=groups['A']['delta_ns']>0 and groups['E']['delta_ns']==0
    decision='固定时序下 ±60 ms 等均值抖动使 CPU 查表组的等待下界增大，NPU 组均值不变。' if supported else '等均值抖动的联合假设未通过。'
    data=dict(groups=groups,supported=supported,limits=LIMITS,decision=decision,
              next='实机按相同输入交错发压，比较固定与抖动场景，记录真实派发偏移和新增排队。')
    lines=['# 短文本派发抖动重放','',decision,'',LIMITS,'','控制组每轮重复原派发时刻两次。抖动组每轮提前及延后 60 ms 各一次。单位为 ms。','',
           '|图片路径|固定均值|抖动均值|固定最大|抖动最大|跨越首图完成点|','|---|---:|---:|---:|---:|---:|']
    for k,title in zip('NAE',['CPU 原版','CPU 查表','NPU 查表与重排']):
        g=groups[k]
        lines.append('|'+title+'|'+''.join(f"{g[a][v]:.2f}|" for v in ('mean_ms','max_ms') for a in ('control','jitter'))+f"{g['crossings']}/8|")
    lines+=['','每轮设 d 为首图结束减原派发时刻。两次等待之和的增量等于 max(0,60−|d|)。均值不变仍可能伴随最大值增加。', '', data['next']]
    out.mkdir(exist_ok=True,parents=True)
    (out/'result.json').write_text(json.dumps(data,ensure_ascii=False,indent=2))
    (out/'jitter.md').write_text('\n'.join(lines))

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
