"""Decompose host preprocessing by whole mixed wave, never by event order."""
import argparse
from collections import defaultdict
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path

if __package__:
    from .wave_images import analyze as image_stages, LABELS
else:
    from wave_images import analyze as image_stages, LABELS

ROOT=Path(__file__).resolve().parents[1]
SOURCES=('mixed.raw','mixed.stages','live_switch.py','mixed.py')
MODES={'N':('N','cpu'),'A':('A','cpu'),'E':('device_lut','npu:0')}
LIMITS=('历史混跑，每组八轮，每轮四图。跨组裁剪不同。各区间用本身的单调时钟起止计算。'
        '调用没有请求标识，只核算轮均值。主机计时含等待，不能推断设备占用、TTFT、平台亲和或因果。')
DECISIONS={'supported':'NPU 组预处理时长增加，图像调用的增量大于其余部分的增量。',
           'refuted':'预处理未增加，或图像调用增量未超过其余部分的增量。',
           'undetermined':'原始数据或覆盖校验不足，不能分解。'}


def inputs(base,manifest):
    data={name:(base/'E'/name).read_bytes() for name in SOURCES}
    hashes=json.loads(manifest.read_text())
    if any(sha256(v).hexdigest()!=hashes['E/'+k] for k,v in data.items()):
        raise ValueError('source drift')
    # This meter was recorded separately from the original archive manifest.
    stamp=(base/'code.sha').read_bytes()
    if sha256(stamp).hexdigest()!='5edc76232a2d04b6b1c71d0cd8a51de8220c9f65ba02c1c037da1adc694ec31e':
        raise ValueError('source list changed')
    stamps={Path(line.split()[-1]).name:line.split()[0] for line in stamp.decode().splitlines()}
    if (sha256((base/'omni_meter.py').read_bytes()).hexdigest()!=stamps['omni_meter.py']
            or stamps['live_switch.py']!=hashes['E/live_switch.py']):
        raise ValueError('meter mismatch')
    return data['mixed.raw'].decode(),data['mixed.stages'].decode()


def analyze(raw,stages):
    groups=image_stages(raw,stages)['groups']
    events=defaultdict(list)
    for line in stages.splitlines():
        t,_,_,_,rid,stage,name=line.split()
        if stage=='preprocessing' and name in ('preprocess_start','preprocess_end'):
            events[rid,name].append(int(t))
    waves=list(map(json.loads,raw.splitlines()))
    keys={(w['tag'],w['n']) for w in waves}
    if len(waves)!=36 or keys!={(tag,n) for tag in 'TNAE' for n in range(-1,8)}:
        raise ValueError('batch coverage')
    out={k:[] for k in LABELS}
    last=-1
    ids=set()
    for w in waves:
        tag,n,rows,calls=w['tag'],w['n'],w['rows'],w['events']
        count=0 if tag=='T' else 4
        if [r['kind'] for r in rows]!=['text']*2+['jpeg']*count or len(calls)!=count:
            raise ValueError('wrong wave')
        if min(r['start'] for r in rows)<=last:
            raise ValueError('overlapping waves')
        last=max(r['end'] for r in rows)
        windows=[]
        for r in rows:
            rid=r['rid']
            (a,)=events[rid,'preprocess_start']
            (b,)=events[rid,'preprocess_end']
            if rid in ids or not r['start']<=a<b<=r['end']:
                raise ValueError('invalid preprocessing')
            ids.add(rid)
            windows.append((a,b))
        if not count or n<0:
            continue
        mode,device=MODES[tag]
        if any((c['mode'],c['device'],c['tiles'])!=(mode,device,7) for c in calls):
            raise ValueError('route or tile count')
        spans=[(c['start'],c['end']) for c in calls]
        if (len(set(spans))!=4 or any(type(x)!=int for pair in spans for x in pair)
                or max(a for a,b in spans)>=min(b for a,b in spans)
                or any(s<=a and b<=t for a,b in spans for s,t in windows[:2])):
            raise ValueError('ambiguous coverage')
        matches=sum(all(s<=a and b<=t for (s,t),(a,b) in zip(windows[2:],order))
                    for order in permutations(spans))
        if not matches:
            raise ValueError('no full matching')
        p=sum(groups[tag]['rounds'][n]['durations_ns'])
        c=sum(b-a for a,b in spans)
        out[tag].append(dict(n=n,p=p,c=c,r=p-c,matches=matches))
    if set(events)!={(rid,k) for rid in ids for k in ('preprocess_start','preprocess_end')}:
        raise ValueError('extra stages')
    totals={k:[sum(x[f] for x in rows) for f in 'pcr'] for k,rows in out.items()}
    change={k:[x-y for x,y in zip(v,totals['N'])] for k,v in totals.items()}
    dp,dc,dr=change['E']
    return dict(rounds=out,totals=totals,change=change,
                verdict='supported' if dp>0 and dc>dr else 'refuted')


def render(doc):
    page=['# 图文混跑中的图像调用时长','',doc['decision'],'',LIMITS]
    if doc['verdict']=='undetermined':
        return '\n'.join(page)
    page+=['','阶段日志第 1 列为主机单调时钟纳秒。P 为预处理，C 从调用 process_image 实现前计到返回、访问像素、校验并打开日志文件后，R 为 P 减 C。R 包含调用外的主机工作和等待。各轮先分别取四图均值，再按八轮等权。差值相对原版八轮均值，正数表示时延增加。单位为 ms。',
           '','混跑调用取自 mixed.raw 每轮内嵌事件。每次调用处理 7 个图块。每轮四个调用重叠且存在四对四区间包含匹配。匹配仅核对覆盖，均值不依赖具体匹配。计时器摘要单独核对 code.sha，采集脚本及两份混跑日志核对原档摘要。','',
           '|路径|模式|输出|P|C|R|ΔP|ΔC|ΔR|','|---|---|---|---:|---:|---:|---:|---:|---:|']
    def cells(nums):
        return '|'.join(f'{x/32e6:.4f}' for x in nums)
    for tag,name in LABELS.items():
        mode,device=MODES[tag]
        page.append(f"|{name}|{mode}|{device}|"+cells(doc['totals'][tag]+doc['change'][tag])+'|')
    page+=['','## 逐轮对照','','若 ΔP ≤ 0 或 ΔC ≤ ΔR，将该轮标为反例。最终判断使用八轮组均值。','',
           '|路径|轮次|P|C|R|ΔP|ΔC|ΔR|合法匹配数|NPU 反例|','|---|---:|---:|---:|---:|---:|---:|---:|---:|---|']
    for tag,rows in doc['rounds'].items():
        for x in rows:
            vals=[8*x[f] for f in 'pcr']
            d=[a-b for a,b in zip(vals,doc['totals']['N'])]
            flag='是' if tag=='E' and (d[0]<=0 or d[1]<=d[2]) else '—'
            page.append(f"|{LABELS[tag]}|{x['n']+1}|"+cells(vals+d)+f"|{x['matches']}|{flag}|")
    return '\n'.join(page+['',doc['next'],''])


def run(out):
    try:
        doc=analyze(*inputs(ROOT.parent/'tests/omni_gil/size16',ROOT/'archive/1216-omni/source.json'))
    except (OSError,ValueError,KeyError,TypeError,IndexError):
        doc=dict(verdict='undetermined')
    doc.update(limits=LIMITS,decision=DECISIONS[doc['verdict']],
               next='固定相同请求，给图像调用加请求标识，独立对比逐块和合并上传，分开测主机等待及设备执行。')
    out.mkdir(parents=True,exist_ok=True)
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))
    (out/'image_call.md').write_text(render(doc))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    run(p.parse_args().out)
