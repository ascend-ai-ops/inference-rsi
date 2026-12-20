"""Partition the pinned A/A event archive without rerunning any workload."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni.startup_check import verify


ROOT=Path(__file__).resolve().parents[1]
SOURCE='r20261219-234940-31305d'
MANIFEST='4831144596ed5bb432eda474ce473b560e8f45a4a18c8c020d8613234676ec38'
LIMITS=('仅复算本机普通 ARM64 合成 A/A 档案。此前执行顺序假设未通过。'
        '本次只描述这批样本的时间分布，不能判定缓存、频率或调度机制，也不能推断实际 TTFT 或鲲鹏收益。')


def require(condition):
    if not condition:
        raise ValueError('incomplete A/A archive')


def archive(db):
    folder=db/SOURCE
    encoded=(folder/'manifest.json').read_bytes()
    require(sha256(encoded).hexdigest()==MANIFEST)
    manifest=json.loads(encoded)
    require(set(manifest)=={p.name for p in folder.iterdir() if p.is_file()}-{'manifest.json'})
    for name,digest in manifest.items():
        require(Path(name).name==name)
        content=(folder/name).read_bytes()
        require(sha256(content).hexdigest()==digest)
        if name in ('position_check.py','natural_check.py','ahead_check.py'):
            require(content==Path(__file__).with_name(name).read_bytes())
        if name=='result.json':
            raw=json.loads(content)
        if name=='record.json':
            record=json.loads(content)
    require(record['name']=='position' and record['run']==SOURCE and record['kind']=='codex')
    require(record['feedback'][0]['verdict']=='refuted' and not record['auto_promote'])
    require(raw['compiler']['seed']==710512 and raw['compiler']['function']=='unroll4')
    require(raw['pins']['binary']==manifest['lookup.so'] and raw['pins']['source']==manifest['lookup.c'])
    require(raw['harness']==manifest['natural.py'] and raw['pins']['classifier']==manifest['segmented_text.py'])
    return raw


def boundaries(arm):
    images=[(event,ns) for event,lane,_,ns in arm['events'] if lane=='image']
    def times(kind):
        values=[ns for event,ns in images if event==kind]
        require(len(values)==5)
        return values
    return [min(times('put')),min(times('start')),max(times('publish'))]


def intervals(stamps):
    put,start,end=stamps
    require(put<start<end)
    return [start-put,end-start,end-put]


def extract(raw):
    rows={}
    for name,pairs in raw['loads'].items():
        group=rows[name]=[]
        for pair in pairs:
            first,second=(boundaries(pair[label]) for label in pair['order'].lower())
            delta=[y-x for x,y in zip(intervals(first),intervals(second))]
            require(delta[0]+delta[1]==delta[2])
            group.append(dict(group=pair['group'],index=pair['index'],order=pair['order'],
                              first=first,second=second,delta=delta))
    return rows


def report(checked):
    lines=['# 五图整批时差出现在哪个阶段','',LIMITS,'',
           f'[原始 A/A 实验](../{SOURCE}/position.md)','',checked['reason'],'',
           '两侧均使用图 4 文 1 独立准入。AB 表示 A 先执行，BA 表示 A′ 先执行。每种顺序 25 对。'
           '每对取后执行用时减先执行用时，正数表示后执行更慢。','',
           '启动前从第一张图入队算到任一图片最早开始计算。启动后算到五图结果全部发布，包含其他图的排队与发布。'
           '每对的前后两段差值相加都等于整批差。文本等待不参与拆分。','',
           '## 净时差合计','',
           '|负载|顺序|整批正/负/零对数|启动前 ms|启动后 ms|整批 ms|启动前占净差|',
           '|---|---|---:|---:|---:|---:|---:|']
    def ms(values):
        return '|'.join(f'{v/1e6:+.6f}' for v in values)
    def us(values):
        return '|'.join(f'{v/1000:+.3f}' for v in values)
    for shape,orders in checked['loads'].items():
        for order,s in orders.items():
            pre,post,total=s['sums']
            share=f'{pre/total:.2%}' if total>0 else '净差非正'
            lines.append(f"|{shape}|{order}|{s['positive']}/{s['negative']}/{s['ties']}|{ms(s['sums'])}|{share}|")
    lines+=['','仅七图块参与判定。每种顺序均要求整批净差为正且启动前净差严格超过其一半。'
            '这里的比例按有符号净差计算，两段方向相反时可能超出 0% 至 100%，不能当作请求耗时占比。','',
            '## 逐对差值的中位数','',
            '分别取各列中位数，不能将三列中位数视为加法等式。','',
            '|负载|顺序|启动前 μs|启动后 μs|整批 μs|','|---|---|---:|---:|---:|']
    for shape,orders in checked['loads'].items():
        for order,s in orders.items():
            lines.append(f"|{shape}|{order}|{us(s['medians'])}|")
    lines+=['','## 分组核对','','每组每种顺序各 5 对，含负值与持平样本。','',
            '|负载|顺序|组号|启动前合计 ms|启动后合计 ms|整批合计 ms|启动前中位 μs|启动后中位 μs|整批中位 μs|',
            '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for shape,orders in checked['loads'].items():
        for order,s in orders.items():
            for g in s['groups']:
                lines.append(f"|{shape}|{order}|{g['group']}|{ms(g['sums'])}|{us(g['medians'])}|")
    return '\n'.join(lines)+'\n'


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    doc=dict(source=SOURCE,manifest=MANIFEST,limits=LIMITS)
    try:
        raw=archive(ROOT/'archive')
        doc['rows']=extract(raw)
        checked=verify(raw,doc['rows'])
    except (OSError,ValueError,TypeError,KeyError,IndexError) as exc:
        doc.update(blocker=type(exc).__name__,decision='原始归档或时序缺失。',next='核对原始 A/A 档案。')
    else:
        doc.update(decision=checked['reason'],next='按实测阶段设计隔离变量，不改变原执行顺序结论。')
        if checked.get('loads'):
            (out/'startup.md').write_text(report(checked))
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
