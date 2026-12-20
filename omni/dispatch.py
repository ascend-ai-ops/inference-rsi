"""Locate the startup difference in the pinned same-configuration A/A data."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni import startup
from omni.dispatch_check import verify
from omni.startup import require


ROOT=Path(__file__).resolve().parents[1]
SOURCE='r20261220-001050-bcecdc'
MANIFEST='7404099b0b5ec2f537b73096c430c8009fd6d3e7ebff0115c79d0d055b9320e8'
LIMITS=('仅定位本机普通 ARM64 合成 A/A 档案内的时差。原执行顺序假设仍未通过。'
        '时段包含并发调度和记录开销，无法据此判断单线程等待、硬件原因、业务 TTFT 或鲲鹏收益。')


def archive(db):
    raw=startup.archive(db)
    folder=db/SOURCE
    encoded=(folder/'manifest.json').read_bytes()
    require(sha256(encoded).hexdigest()==MANIFEST)
    manifest=json.loads(encoded)
    require(set(manifest)=={p.name for p in folder.iterdir() if p.is_file()}-{'manifest.json'})
    for name,digest in manifest.items():
        require(Path(name).name==name)
        content=(folder/name).read_bytes()
        require(sha256(content).hexdigest()==digest)
        if name in ('startup.py','startup_check.py'):
            require(content==Path(__file__).with_name(name).read_bytes())
        if name=='record.json':
            record=json.loads(content)
        if name=='result.json':
            prior=json.loads(content)
    require(record['run']==SOURCE and record['kind']=='codex' and record['name']=='startup')
    require(record['feedback'][0]['verdict']=='supported' and not record['auto_promote'])
    require(prior['source']==startup.SOURCE and prior['manifest']==startup.MANIFEST)
    return raw,prior['rows']


def boundaries(arm):
    stamps,ids=[],[]
    for kind in ('put','get','dispatch','start'):
        matches=[(ns,key) for event,lane,key,ns in arm['events'] if event==kind and lane=='image']
        require(len(matches)==5)
        stamp,key=min(matches)
        stamps.append(stamp)
        ids.append(key)
    require(all(a<b for a,b in zip(stamps,stamps[1:])))
    return stamps,ids


def extract(raw):
    rows={}
    for shape,pairs in raw['loads'].items():
        items=rows[shape]=[]
        for pair in pairs:
            (first,a),(second,b)=(boundaries(pair[k]) for k in pair['order'].lower())
            offsets=[y-x for x,y in zip(first,second)]
            delta=[v-u for u,v in zip(offsets,offsets[1:])]
            delta.append(offsets[-1]-offsets[0])
            items.append(dict(group=pair['group'],index=pair['index'],order=pair['order'],
                              first=first,second=second,ids=[a,b],delta=delta))
    return rows


def report(checked):
    lines=['# 五图批次启动前的时差分布','',checked['reason']+'。'+LIMITS,'',
           f'[原始 A/A 对照](../{startup.SOURCE}/position.md) · [前次两阶段拆分](../{SOURCE}/startup.md)','',
           '同配置 A 与 A′ 交替先执行，AB 表示 A 先执行，BA 表示 A′ 先执行。每组每种顺序各 5 对，共 5 组。'
           '所有差值均为后执行减先执行，正值表示后执行耗时更长。','',
           '分别取五张图最早的入队、出队、派发和计算开始标记。派发标记位于调用工作池 submit 之前。'
           '首次开始计算的图片可能与首次派发的图片不同，表中列出这种情况在先、后执行侧各出现多少次。','',
           '## 有符号差值合计','',
           '|负载|顺序|入队到出队 ms|出队到派发 ms|派发到开始 ms|启动前总计 ms|末段占净差|跨图次数（先 / 后）|',
           '|---|---|---:|---:|---:|---:|---:|---:|']
    def ms(values):
        return '|'.join(f'{v/1e6:+.6f}' for v in values)
    def us(values):
        return '|'.join(f'{v/1000:+.3f}' for v in values)
    for shape,orders in checked['loads'].items():
        for order,s in orders.items():
            last,total=s['sums'][2:]
            share=f'{last/total:.2%}' if total>0 else '总计非正'
            lines.append(f"|{shape}|{order}|{ms(s['sums'])}|{share}|{s['cross_first']} / {s['cross_second']}|")
    lines+=['','逐对核对三段之和等于上轮启动前差。七图块两种顺序的启动前净差都须为正，且末段净差分别严格过半才通过。'
            '224 仅作参照。负差可抵消正差，净差的比值不能解读为耗时占比。','',
            '## 逐对差值的中位数','',
            '|负载|顺序|入队到出队 μs|出队到派发 μs|派发到开始 μs|启动前总计 μs|',
            '|---|---|---:|---:|---:|---:|']
    for shape,orders in checked['loads'].items():
        for order,s in orders.items():
            lines.append(f"|{shape}|{order}|{us(s['medians'])}|")
    lines+=['','## 分组核对','','各列独立计算中位数，各段中位数相加未必等于总计的中位数。','',
            '|负载|顺序|组|入队至出队合计 ms|出队至派发合计 ms|派发至开始合计 ms|启动前合计 ms|'
            '入队至出队中位 μs|出队至派发中位 μs|派发至开始中位 μs|启动前中位 μs|',
            '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for shape,orders in checked['loads'].items():
        for order,s in orders.items():
            for g in s['groups']:
                lines.append(f"|{shape}|{order}|{g['group']}|{ms(g['sums'])}|{us(g['medians'])}|")
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    doc=dict(source=SOURCE,manifest=MANIFEST,limits=LIMITS)
    try:
        raw,prior=archive(ROOT/'archive')
        doc['rows']=extract(raw)
        checked=verify(raw,prior,doc['rows'])
    except (OSError,ValueError,TypeError,KeyError,IndexError) as exc:
        doc.update(blocker=type(exc).__name__,decision='归档或时序缺失。',next='核对两份历史档案。')
    else:
        doc.update(decision=checked['reason'],next='核对原始时序及启动前拆分。')
        if checked.get('loads'):
            (out/'dispatch.md').write_text(report(checked))
            doc['next']='根据分段结果设计单变量对照，区分测量偏差与实际调度开销。'
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
