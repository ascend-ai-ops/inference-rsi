"""Offline evaluation and append-only trial registry. No hardware actions."""
import argparse, csv, hashlib, json, math, shutil, statistics, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT/'archive'
mean = statistics.mean
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def check(ok, msg):
    if not ok:
        raise ValueError(msg)

def evaluate(t):
    """One paired, interleaved workload per trial. Never promote automatically."""
    pairs = t['pairs']
    check(pairs and set(pairs)<= {'kp','x86'}, 'unknown host')
    gains = {}
    reasons = []
    for host, rows in pairs.items():
        check(rows, 'missing rounds')
        changes = []
        for r in rows:
            a,b = r['base'],r['candidate']
            check(a['workload']==b['workload']==t['workload'], 'workload mismatch')
            check(a['environment']==b['environment']==rows[0]['base']['environment'], 'environment mismatch')
            check(a['output'] and a['output']==b['output'], 'output mismatch')
            for k in ('ttft','tpot','e2e'):
                x,y = a[k],b[k]
                check(all(type(z) in (int,float) and math.isfinite(z) and z>0 for z in (x,y)), k)
            changes.append(1-b['ttft']/a['ttft'])
        if len(rows)<2 or {r['order'] for r in rows}!={'AB','BA'}:
            reasons.append(host+' 缺少交错复测')
        if any(v<0 or (host=='kp' and v==0) for v in changes):
            reasons.append(host+' 首字方向未通过')
        gains[host]=100*mean(changes)
        for k in ('tpot','e2e'):
            if mean(r['candidate'][k] for r in rows)>mean(r['base'][k] for r in rows):
                reasons.append(host+' '+k+' 时延增加，待复核')
    if set(gains)!={'kp','x86'}:
        reasons.append('缺跨平台对照')
    elif gains['kp']<=gains['x86']:
        reasons.append('鲲鹏降幅未超过 x86')
    if t['kind']!='code':
        reasons.append('非代码贡献')
    if not t.get('mechanism_evidence'):
        reasons.append('缺机制证据')
    return dict(ttft_reduction_pct=gains, review=reasons or ['进入人工复核，核对跨机差距、机制与混跑'])

def save(name, files, meta):
    check(name and name.isascii() and name.replace('-','').isalnum(), 'invalid id')
    dst=DB/name
    DB.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DB) as tmp:
        folder=Path(tmp)
        for key,p in files.items():
            shutil.copyfile(p,folder/key)
        (folder/'record.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2,allow_nan=False))
        (folder/'manifest.json').write_text(json.dumps({p.name:digest(p) for p in sorted(folder.iterdir())},indent=2))
        check(not dst.exists(),'id already archived')
        folder.rename(dst)

def replay():
    src=ROOT.parent/'tests/omni_gil/size16'
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        for sub in 'NAE':
            shutil.copytree(src/sub,d/sub)
        for f in ['combination.py','analyze.py']:
            shutil.copy(src/f,d)
        for f in ['combination.py','E/queue_check.py']:
            subprocess.run([sys.executable,'-E',str(d/f)],check=True,stdout=subprocess.DEVNULL)
        for f in ['combo.json','combo_extra.json']:
            check(json.loads((src/f).read_text())==json.loads((d/f).read_text()),'summary drift '+f)
        data=json.loads((d/'combo.json').read_text())
        extra=json.loads((d/'combo_extra.json').read_text())
        with (d/'E/短文本分段.csv').open(encoding='utf-8-sig') as fp:
            q={r['路径']:r for r in csv.DictReader(fp) if r['轮次']=='均值'}
        report=['# 1216 三路径复核','', 'MiniCPM-o 4.5，1152×768，四并发。新图和重放各 32 条每组。混跑每组 8 轮，同源不同裁剪。各行以本行原版为基线。','','|场景与指标|原版|CPU 查表|NPU 查表与重排|','|---|---:|---:|---:|']
        for label,z,metrics in [('新图',data['1152×768'],['host','ttft','tpot','e2e']),('重放',extra['hot'],['ttft','tpot','e2e']),('混跑文本',extra['mixed'],['ttft','tpot'])]:
            for k in metrics:
                x=z['N'][k]
                report.append(f'|{label} {k}|{x:.2f}|'+''.join(f'{z[m][k]:.2f} ({100*(z[m][k]/x-1):+.2f}%)|' for m in 'AE'))
        report+=['','单位为 ms，TPOT 为 ms/token。正值表示时延增加。混跑 TTFT 来自短文本，TPOT 来自并行长文本。','']
        for m,key in [('A','cpuMatches'),('E','matches')]:
            loss=[s for s,v in data.items() if v[m]['ttft']>=v['N']['ttft']]
            report.append(f"- {m} 输出及停止原因一致 {sum(v[key] for v in data.values())}/480。新图首字未缩短的尺寸有 {'、'.join(loss) or '无'}。")
        for m in 'NAE':
            check(abs(float(q[m]['TTFT'])-extra['mixed'][m]['ttft'])<.001,'trace mismatch')
        for k in ['TTFT','派发至开始预处理','调度入队至Prefill开始','Prefill']:
            report.append(f"- 混跑短文本 {k} 相对原版变化 {float(q['E'][k])-float(q['N'][k]):+.2f} ms。")
        report+=['','判断为单机候选。三组各启动一次，缺 x86 同口径复测。短文本派发等待增加，设备资源归因未定。']
        print('\n'.join(report))
        dst=DB/'1216-omni'
        if dst.exists():
            check((dst/'review.md').read_text()=='\n'.join(report),'review changed')
            return
        (d/'review.md').write_text('\n'.join(report))
        (d/'source.json').write_text(json.dumps({str(p.relative_to(src)):digest(p) for p in sorted(src.rglob('*')) if p.is_file() and (p.relative_to(src).parts[0] in ['N','A','E','prototype','combination.py','analyze.py']) and p.suffix not in ['.pyc','.csv']},indent=2))
        save('1216-omni',{p.name:p for p in [d/'review.md',d/'source.json',d/'combo.json',d/'combo_extra.json',d/'E/短文本分段.csv',Path(__file__)]},dict(hypothesis='归一化与重排卸载可减少图片请求首字等待',decision='保留候选，混跑回退',next='对比相同混跑期间图片处理耗时和文本等待，逐块上传与合并上传做单变量实验'))

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['replay','record','status'])
    parser.add_argument('file',nargs='?',type=Path)
    args=parser.parse_args()
    if args.action=='replay':
        replay()
    elif args.action=='record':
        t=json.loads(args.file.read_text())
        for k in ['id','hypothesis','change','next','evidence','workload','kind','parent']:
            check(isinstance(t[k],str) and t[k].strip(),k)
        check(t['parent']=='origin' or t['parent'] in [p.parent.name for p in DB.glob('*/record.json')],'unknown parent')
        files={'evidence.zip':args.file.parent/t['evidence'],'loop.py':Path(__file__)}
        try:
            t['result']=evaluate(t)
        except (KeyError,TypeError,ValueError,IndexError) as e:
            t['result']={'invalid':str(e)}
        save(t['id'],files,t)
        print(t['result'])
    else:
        for p in sorted(DB.glob('*/manifest.json')):
            for k,h in json.loads(p.read_text()).items():
                check(digest(p.parent/k)==h,'archive drift '+k)
            if (p.parent/'source.json').exists():
                for k,h in json.loads((p.parent/'source.json').read_text()).items():
                    check(digest(ROOT.parent/'tests/omni_gil/size16'/k)==h,'source drift '+k)
            t=json.loads((p.parent/'record.json').read_text())
            print(p.parent.name,t.get('decision',t.get('result')),t['next'])
if __name__=='__main__':
    main()
