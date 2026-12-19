"""Decompose an immutable four-worker trace without running the kernels again."""
import argparse
import hashlib
import json
from pathlib import Path

if __package__:
    from .parallel_parts_check import verify
else:
    from parallel_parts_check import verify

SOURCE='r20261219-210006-73aa73'
DIGEST='ac694b0113e6970a4d1c324c3d8015cbdb8bd0056d015c4ac0eab781571fd8c8'
LIMITS=('普通 ARM64 合成 RGB 四线程，重放一份冻结计时，未新增测量。执行区间包含线程可能被暂停的时间。'
        '无法从时长区分缓存、带宽或调度原因，结论不外推鲲鹏、昇腾或服务 TTFT。')


def read_trace(db):
    content=(db/SOURCE/'pairs.json').read_bytes()
    if hashlib.sha256(content).hexdigest()!=DIGEST:
        raise ValueError('frozen four-worker trace changed')
    return json.loads(content)


def split(span):
    """Use twice the duration in ns to keep the median of four exact."""
    release=span['release']
    workers=span['workers']
    if len(workers)!=4 or any(not 0<=ready<=release<=start<end for ready,start,end in workers):
        raise ValueError('incorrect release or worker interval')
    latest=max(start for _,start,_ in workers)
    if latest>=min(end for _,_,end in workers):
        raise ValueError('missing four-way overlap')
    times=sorted(end-start for _,start,end in workers)
    w=2*(max(end for _,_,end in workers)-release)
    m=times[1]+times[2]
    l=2*times[-1]-m
    r=w-2*times[-1]
    if w!=m+l+r or not 0<=r<=2*(latest-release):
        raise ValueError('invalid decomposition')
    return w,m,l,r


def analyze(raw):
    loads={}
    for block in raw['blocks']:
        for shape,group in block['raw'].items():
            dest=loads.setdefault(shape,dict(repeats=group['repeats'],pairs=[]))
            for pair in group['pairs']:
                row={'order':pair['order']}
                for tag in 'ab':
                    spans=pair[tag]['spans']
                    if len(spans)!=dest['repeats'] or not spans:
                        raise ValueError('repeat count changed')
                    row[tag]=[sum(axis) for axis in zip(*(split(span) for span in spans))]
                dest['pairs'].append(row)
    return dict(loads=loads)


def table_row(label,rows,repeats):
    # Equal repeat counts on both sides. Divide only when printing the sum of means.
    w,m,l,r=[sum(p['b'][i]-p['a'][i] for p in rows) for i in range(4)]
    n=len(rows)
    den=2*repeats
    h=2*l-w
    yes=w>0 and h>0
    gate='满足' if yes else '反例'
    if w>2000*n*den and h>10000*n*den:
        bound='满足'
    elif w<=-2000*n*den or h<=-10000*n*den:
        bound='不满足'
    else:
        bound='未定'
    values='|'.join(f'{v/(den*1000):+.3f}' for v in (w,m,l,r,h))
    return f'|{label}|{n}|{values}|{gate}|{bound}|'


def render(doc,stats):
    result={'refuted':'至少一类目标负载不满足，否证假设。','supported':'两类目标负载均满足且通过敏感性检查。',
            'undetermined':'点估计满足，敏感性检查不足以确认稳健性。'}[stats['verdict']]
    lines=['# 四线程查表整批时延分解','',result,'',LIMITS,'',
           f'冻结来源 [{SOURCE}](../{SOURCE}/parallel_lut.md)。A 每轮展开四个分量，B 展开三个。'
           '目标是判断七图块和宽图的增量是否主要来自最慢线程与典型线程之间的差距。其余三类作为参照。','',
           'W 从放行到最后完成。M 是四个线程各自从开始到完成所用时间的中位数。'
           'L 是最长执行时长减 M。R 是 W 减最长执行时长，介于零和最晚启动偏差之间。'
           '最后完成的线程未必执行最久，R 不能解释成全部同步开销。每批核对 W = M + L + R。','',
           '各列均为微秒。每对先分别对两侧重复批次取均值，再取 B 减 A。多对行取差值之和，'
           '正号表示时延增加。只有 ΣΔW > 0 且 H = 2ΣΔL − ΣΔW > 0 才判为满足。'
           '两类目标分别判断，任一不满足即可否证。汇总不使用分量中位数相加。','',
           '量化检查假定所有时间戳的误差在同一个宽 1 微秒的区间内。每批 W、最长时长、M 的误差各至多 1 微秒，'
           'L 至多 2 微秒。n 对差值之和的 W 和 H 保守误差界分别为 2n 和 10n 微秒。'
           '未定表示界内无法排除变化，不代表已有翻转证据。零读数无法排除小于时钟刻度的开销。'
           '表格显示值保留三位小数，判定使用未舍入的整数。','']
    def header():
        lines.extend(['|负载或分组|对数|ΣΔW|ΣΔM|ΣΔL|ΣΔR|H|点估计|量化界内|',
                      '|---|---:|---:|---:|---:|---:|---:|---|---|'])
    header()
    for shape,group in doc['loads'].items():
        lines.append(table_row(shape,group['pairs'],group['repeats']))
    for shape,group in doc['loads'].items():
        pairs=group['pairs']
        r=group['repeats']
        flip='有' if shape in stats['order_flip'] else '无'
        lines.extend(['',f'## {shape}','','每侧重复 '+str(r)+' 批。按 AB、BA 分层后相对汇总判定'+flip+'翻转。',
                      f"反例组号 {stats['block_failures'][shape]}，反例对号 {stats['counterexamples'][shape]}。",''])
        header()
        for order in ('AB','BA'):
            lines.append(table_row(order,[p for p in pairs if p['order']==order],r))
        for offset in range(0,50,10):
            lines.append(table_row(f'组 {offset//10+1}',pairs[offset:offset+10],r))
        for i,pair in enumerate(pairs,1):
            lines.append(table_row(f"{i} {pair['order']}",[pair],r))
    return '\n'.join(lines)+'\n'


def run(out):
    raw=read_trace(Path(__file__).resolve().parents[1]/'archive')
    doc=analyze(raw)
    stats=verify(raw,doc)
    out.mkdir(parents=True,exist_ok=True)
    (out/'parallel_parts.md').write_text(render(doc,stats))
    for name,value in [('parts',doc),('result',dict(decision='按冻结四线程区间复算负载时延构成。',
            limits=LIMITS,next='保留分组和顺序反例，停止重复展开因子筛选。待上机核对鲲鹏与混跑服务。'))]:
        with (out/(name+'.json')).open('x') as f:
            json.dump(value,f,ensure_ascii=False,indent=2,allow_nan=False)


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
