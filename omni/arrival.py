"""Replay text dispatch offsets against fixed historical image worker intervals."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import mean
import sys

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))
from offline import thread_evidence

OFFSETS = (-60, -30, 0, 30, 60)
LABELS = {'N':'CPU 原版', 'A':'CPU 查表', 'E':'NPU 查表与重排'}
HYPOTHESIS = '短文本晚派发 60 ms，CPU 查表组四张图占满工作线程的等待消失，NPU 组各轮仍需等待。'
LIMITS = ('固定四张图的线程和起止时刻，仅移动短文本在服务端的派发时刻。'
          '只估计等待图片线程空出的时间，排除交接、调度及设备反馈。'
          '未实测新的到达时序、TTFT 或吞吐，推迟请求本身也有成本。')

def replay(raw, stages):
    data = thread_evidence(raw, stages)
    if set(data) != set(LABELS):
        raise ValueError('historical three-arm trial required')
    times = {}
    for line in stages.splitlines():
        v = line.split()
        if len(v)==7 and v[5]=='preprocessing':
            times[v[4],v[6]] = int(v[0])
    # Restrict all five offsets to the period after all four images started.
    for w in map(json.loads,raw.splitlines()):
        if w['n']<0 or w['tag']=='T':
            continue
        short = times[w['rows'][1]['rid'],'stage_dispatch']
        latest = max(times[r['rid'],'preprocess_start'] for r in w['rows'][2:])
        if latest > short + min(OFFSETS)*1_000_000:
            raise ValueError('shift precedes last image start')
    results = {}
    for tag, group in data.items():
        if group['all_busy'] != group['n'] or group['reused'] != group['n']:
            raise ValueError('expected four occupied workers and text worker reuse')
        by_offset = {}
        for dx in OFFSETS:
            ms = [max(0.0, group['rounds'][n]['first_end_ms'] - dx) for n in range(group['n'])]
            by_offset[str(dx)] = dict(blocked=sum(x>0 for x in ms),mean_ms=mean(ms),rounds_ms=ms)
        results[tag] = dict(n=group['n'],actual_wait_ms=group['wait_ms'],
                            mean_handoff_ms=group['gap_ms'],offsets=by_offset)
    return results

def analyze(path, manifest=None):
    base=dict(kind='arrival_replay', hypothesis=HYPOTHESIS, limits=LIMITS,auto_promote=False)
    try:
        logs = {name:(path/name).read_bytes() for name in ('mixed.raw','mixed.stages')}
        base['files']={name:hashlib.sha256(content).hexdigest() for name,content in logs.items()}
        if manifest is not None and manifest.is_file():
            expected=json.loads(manifest.read_text())
            if not isinstance(expected,dict) or any(expected.get('E/'+k)!=v for k,v in base['files'].items()):
                raise ValueError('manifest mismatch')
        groups=replay(logs['mixed.raw'].decode(),logs['mixed.stages'].decode())
    except (FileNotFoundError,ValueError,KeyError,IndexError,TypeError,OSError) as exc:
        missing=isinstance(exc, FileNotFoundError)
        return dict(base,state='missing' if missing else 'invalid',reason=type(exc).__name__,
                    decision='缺少历史混跑原始文件，跳过重放。' if missing else '历史数据或四线程假设未通过校验，不作推断。',
                    next='核对 mixed.raw、mixed.stages 及记录摘要。')
    a,e=(groups[k]['offsets']['60'] for k in ('A','E'))
    supported=a['blocked']==0 and e['blocked']==groups['E']['n']
    return dict(base,state='ok',groups=groups,supported=supported,
                decision=f"固定图片时序，短文本晚派发 60 ms 后，CPU 查表组 {a['blocked']}/{groups['A']['n']} 轮等待图片线程，NPU 组 {e['blocked']}/{groups['E']['n']} 轮仍等待，后者平均 {e['mean_ms']:.2f} ms。",
                next='实机分别在发图后 30、60、90、120、150 ms 发短文本，按服务端实际派发偏移复核等待和整轮完成时间。')

def render(report):
    lines=['# 短文本派发时刻与图片线程等待','','假设为'+report['hypothesis'],'',report['decision'],'',LIMITS]
    if report['state']=='ok':
        lines+=['','| 路径 | 实测派发至开始 | 提前 60 | 提前 30 | 原时刻 | 推后 30 | 推后 60 |',
                '|---|---:|---:|---:|---:|---:|---:|']
        for k,v in report['groups'].items():
            cells=[LABELS[k], f"{v['actual_wait_ms']:.2f}"]
            for dx in OFFSETS:
                d=v['offsets'][str(dx)]
                cells.append(f"{d['mean_ms']:.2f}（{d['blocked']}/{v['n']}）")
            lines.append('| '+' | '.join(cells)+' |')
        lines+=['','单位为 ms。五列重放值为逐轮取 max(0, 首张图片完成时刻 − 模拟派发时刻) 后求均值。括号内为需要等待的轮数。实测列还包含线程交接等开销。']
    return '\n'.join(lines+['','下一步  '+report['next'],''])

def run(out):
    report=analyze(ROOT.parent/'tests/omni_gil/size16/E',ROOT/'archive/1216-omni/source.json')
    out.mkdir(exist_ok=True,parents=True)
    for name,text in [('result.json',json.dumps(report,ensure_ascii=False,indent=2)),('arrival.md',render(report))]:
        with (out/name).open('x',encoding='utf-8') as f:
            f.write(text)
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    r=run(parser.parse_args().out)
    print(json.dumps({k:r[k] for k in ('state','decision','next')},ensure_ascii=False))
    sys.exit(int(r['state']=='invalid'))
