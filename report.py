"""Build the local, human-readable experiment ledger from archived decisions."""
import json
from datetime import datetime,timezone,timedelta
from pathlib import Path
from loop import ROOT,DB

def show(value):
    return str(value).replace('|','/').replace('\n',' ')[:180]

def refresh(update_ops=True):
    runs=ROOT/'runs'
    def read(path):
        return json.loads(path.read_text()) if path.is_file() else {}
    state=read(runs/'state.json')
    devices=read(runs/'availability.json')
    rows=[]
    for path in sorted(DB.glob('*/record.json'),reverse=True):
        t=read(path)
        row=t.get('decision',t.get('result','待审'))
        label=path.parent.name
        if label.startswith('r20'):
            try:
                label=datetime.strptime(label[:16],'r%Y%m%d-%H%M%S').replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=8))).strftime('%m-%d %H:%M')
            except ValueError:
                pass
        refs=[]
        for name,title in [('record.json','记录'),('offline.md','查重与归因'),('result.json','明细'),('arrival.md','时序重放'),('jitter.md','抖动重放'),('review.md','复核'),('score.json','混跑'),('tests.txt','测试'),('lookup.s','汇编')]:
            if (path.parent/name).exists():
                refs.append(f'[{title}](../archive/{path.parent.name}/{name})')
        rows.append('| '+' | '.join([label,show(t.get('kind','历史')),show(row),' · '.join(refs)])+' |')
    lines=['# Omni 推理优化记录','', '状态按最近一次运行更新，时间为北京时间。','']
    # Only workstations with the local service archives opt in. A missing
    # historical source must not block collection or silently show stale data.
    follow=(runs/'ops/follow').exists()
    if follow and update_ops and not (ROOT/'PAUSE').exists():
        try:
            from ops import summary
            summary.refresh(ROOT)
        except (OSError,ValueError,KeyError,TypeError,ArithmeticError,IndexError,AttributeError) as exc:
            lines.append(f'服务档案复算失败（{type(exc).__name__}）。请运行 python3 -m ops replay 排查，旧快照仅供参考。')
        else:
            lines.append('[异构推理服务评估](OPS.md)')
    elif (runs/'OPS.md').exists():
        lines.append('[异构推理服务评估](OPS.md)' if follow else '[最近一次服务快照，未联动](OPS.md)')
    if (runs/'FEEDBACK.md').exists():
        lines.append('[奖励与惩罚](FEEDBACK.md)')
    if (runs/'council/LATEST.md').exists():
        lines.append('[模型研究提案与独立复核](council/LATEST.md)')
    if (runs/'council/AUDIT.md').exists():
        lines.append('[结果审核](council/AUDIT.md)')
    lines.append('')
    if state.get('pending'):
        lines.append('待取回的远端任务 '+state['pending']['id'])
    for k,v in devices.items():
        lines.append(f"- {k}  {v['state']}")
    lines+=['', '下一步  '+state.get('next','等待首轮完成。'),'',
            '| 时间 | 类型 | 结论 | 证据 |','|---|---|---|---|',*rows,
            '', '本机微测、模拟请求和实机时延分别判定。评估器不会发布补丁。']
    tmp=runs/'status.tmp'
    tmp.write_text('\n'.join(lines)+'\n')
    tmp.replace(runs/'STATUS.md')

if __name__=='__main__':
    refresh()
