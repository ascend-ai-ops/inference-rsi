"""Bounded Codex turn: resume hardware work, or execute the next untested hypothesis."""
import argparse
import os
from pathlib import Path

import cycle
import loop
import report

# Local reviewed code only. A changed hypothesis needs its own test and evidence.
TRIALS=[
    ('pair-table','双值联合查表能否用 512 KiB 表换取更低的查表时延？','pair_table',('local_search.py',)),
    ("pair-locality","同一索引集合按表项分组是否降低双值查表时延？","locality",("pair_table.py","local_search.py")),
    ("arrival","固定图像处理时序，短文本晚派发 60 ms 能否等到空闲线程？","arrival",("../offline.py",)),
]
def pending(trials,root,db):
    known={cycle.read(p).get('trial_key') for p in db.glob('*/record.json')}
    for name,hyp,script,deps in trials:
        files=[root/'omni'/f for f in (script+'.py',*deps)]
        if name=='arrival':
            evidence=root.parent/'tests/omni_gil/size16/E'
            inputs=[evidence/'mixed.raw',evidence/'mixed.stages']
            if not all(p.is_file() for p in inputs):
                continue
            signature=cycle.key([name,*(loop.digest(p) for p in files+inputs)])
        else:
            signature=cycle.key([name,*(loop.digest(p) for p in files)])
        if signature not in known:
            return dict(name=name,hypothesis=hyp,files=files,trial_key=signature)
    return None

def proceed(args):
    state=cycle.read(cycle.STATE,{})
    if state.get('pending') and args.offline:
        print('OFFLINE_PENDING')
        return
    last=state.get('last')
    cycle.step(args)
    state=cycle.read(cycle.STATE,{})
    if state.get('pending'):
        print('DEVICE_PENDING')
        return
    parent=state.get('last','origin')
    if parent!=last and cycle.read(loop.DB/parent/'record.json',{}).get('kind')=='online':
        print('DEVICE_REVIEW',parent)
        return
    job=pending(TRIALS,loop.ROOT,loop.DB)
    if not job:
        print('NEEDS_HYPOTHESIS',state.get('next','请检查已有证据并设计一个新实验。'))
        return
    folder=cycle.RUN/cycle.uid()
    folder.mkdir(mode=0o700)
    scripts=job.pop('files')
    result=dict(job,parent=parent,kind='codex',auto_promote=False)
    try:
        if (cycle.RUN/parent/'tests.txt').exists() and last!=parent:
            (folder/'tests.txt').write_bytes((cycle.RUN/parent/'tests.txt').read_bytes())
        else:
            cycle.call(['-m','unittest','discover'],folder/'tests.txt')
        cycle.call([str(scripts[0]),'--out',str(folder)],folder/'run.txt',180)
        data=cycle.read(folder/'result.json')
        for k in ('decision','next'):
            loop.check(isinstance(data[k],str) and data[k].strip(),'missing result field')
        result.update(decision=data['decision'],next=data['next'],limits=data.get('limits','无卡研究'))
    except Exception as exc:
        result.update(decision='实验未完成，检查运行记录。',next='先修复当前失败，再继续。',error=type(exc).__name__)
        result.pop('trial_key')
        cycle.remember(folder,result,[*scripts,*folder.glob('*')])
        raise
    cycle.remember(folder,result,[*scripts,*folder.glob('*'),Path(__file__)])
    cycle.finish(state,folder,result)
    print('TRIAL_RECORDED',folder.name)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--wait',type=int,default=0,choices=range(1001),metavar='SECONDS')
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--no-network',action='store_true')
    args=parser.parse_args()
    args.offline |= args.no_network
    args.force=False
    os.umask(0o077)
    with cycle.locked() as acquired:
        if not acquired or (loop.ROOT/'PAUSE').exists():
            print('PAUSED_OR_BUSY')
            return
        try:
            proceed(args)
        finally:
            report.refresh()
if __name__=='__main__':
    main()
