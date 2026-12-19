"""Replay both routes against a precommitted, independently generated reference."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from omni.segmented_text import eligible
from omni.segments_protocol import REVIEW, encoded, protocol, require
from omni.segments_check import verify
from omni.text_route import LIMITS


PIN='e692958910f4da582f8b9bb7ebb782a1609b70e7285a668688534df04f899235'


def frozen_path(root):
    return root/'runs'/'council'/REVIEW/'segments_freeze.json'


def read_frozen(path):
    raw=path.read_bytes()
    require(sha256(raw).hexdigest()==PIN)
    return json.loads(raw)


def measure(root,frozen):
    # Rebuild the original inputs, source-level branches, template arguments
    # and baseline. Candidate decisions are excluded from the frozen digest.
    actual=protocol(root,eligible)
    decisions={}
    for group,records in actual['groups'].items():
        decisions[group]=[r.pop('after') for r in records]
    require(actual==frozen and sha256(encoded(actual)).hexdigest()==PIN)
    return decisions


def score(frozen,decisions):
    require(set(frozen['groups'])==set(decisions)=={'regression','holdout'})
    samples={}
    for group,records in frozen['groups'].items():
        require(len(records)==len(decisions[group]))
        samples[group]=[dict(case=r['case'],reference=r['reference'],expected=r['expected'],
                             before=r['before'],after=d) for r,d in zip(records,decisions[group])]
    return verify(samples)


def evidence(folder):
    """Give the reviewer per-case typed shapes, never actual requests."""
    frozen=read_frozen(folder/'segments_freeze.json')
    decisions=json.loads((folder/'result.json').read_text())['decisions']
    score(frozen,decisions)
    rows={}
    for name,records in frozen['groups'].items():
        rows[name]=[[r['case'],*r['shape'],r['template'],r['reference'],r['expected'],r['before'],d]
                    for r,d in zip(records,decisions[name])]
    return dict(freeze_hash=PIN,sources=frozen['sources'],functions=frozen['functions'],
                columns=['case','inputs','params','metadata','actual_template_arg','source_branch',
                         'frozen_class','baseline','candidate'],cases=rows,
                rule=frozen['criteria'],scope='旧47例与独立留出分别编号。输入和模板实参均为脱敏形状，str 为非空文字，blank 为空白，额外字段用 extra 加编号表示。not_called 表示未到模板函数。'
                '候选建立之前冻结独立语料生成器、参照分类、真实分支、模板形状与否证条件。复算时核对合并摘要和逐文件指纹，逐例核对原始字段摘要、真实入口、模板参数和新旧决定。'
                '仅接受非空列表，每段为非空白字符串，或仅含 type=text 和非空白 text 的字典。其余顶层、参数、角色与元数据检查均沿用原规则。')


def report(frozen,decisions):
    stats=score(frozen,decisions)
    lines=['# 纯文字分段的准入复核','',LIMITS,'',
           '仅扩展消息内容为非空文字列表的情形。每项必须为非空白字符串或恰好包含 type 和 text 的纯文字对象。'
           '保留原参数和元数据校验。普通队列仍处理未获准的请求。','',
           '候选实现前已固定两组输入和判据。两个集合各自编号。'
           '实际实参仅展示字段和类型，所有原文都以类型替换。','',f'冻结摘要 `{PIN}`','',frozen['criteria'],'',
           '|样本|数量|明确纯文本|原放行|新放行|新误放|仍走普通队列的明确纯文本|',
           '|---|---:|---:|---:|---:|---|---|']
    groups={'regression':'原回归','holdout':'独立留出'}
    for name,label in groups.items():
        g=stats[name]
        lines.append(f"|{label}|{g['count']}|{g['eligible']}|{g['before_accepted']}|{g['after_accepted']}|"
                     f"{g['violations']}|{g['rejected_text']}|")
    lines+=['','## 固定源码核验','','|相对路径|预期 SHA-256|实算 SHA-256|','|---|---|---|']
    for k,v in frozen['sources'].items():
        lines.append(f"|{k}|`{v['expected']}`|`{v['recomputed']}`|")
    for name,label in groups.items():
        lines+=['','## '+label,'','|编号|输入、参数、元数据|实际模板入参|源码分支|预定类别|原队列|新队列|',
                '|---:|---|---|---|---|---|---|']
        for r,d in zip(frozen['groups'][name],decisions[name]):
            lines.append(f"|{r['case']}|`{r['shape']}`|`{r['template']}`|{r['reference']}|{r['expected']}|{r['before']}|{d}|")
    return '\n'.join(lines)+'\n'


def run(out):
    root=Path(__file__).resolve().parents[1]
    out.mkdir(parents=True,exist_ok=True)
    doc=dict(limits=LIMITS,decision='复算分段准入结果。',next='核对分流后取消路径的正确性及设备端混跑。')
    try:
        frozen=read_frozen(frozen_path(root))
        decisions=measure(root,frozen)
        (out/'segments_freeze.json').write_bytes(encoded(frozen))
        (out/'segments.md').write_text(report(frozen,decisions))
        doc.update(decisions=decisions,freeze_hash=PIN)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        import traceback
        traceback.print_exc()
        doc.update(blocker=type(exc).__name__,decision='未取得完整复核证据。',next='核实冻结记录、原始源码及独立参照。')
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
