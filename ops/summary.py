"""A local service view alongside the existing RSI experiment ledger."""
import json
import os
from pathlib import Path
import tempfile

import feedback
import loop
from omni.score import digest
from .evidence import collect, review_queue
from .omni_replay import MAIN, MIX, HOT

HERE = Path(__file__).resolve().parent
POLICY = HERE/'example_slo.json'
HOST = {'kp': '鲲鹏', 'x86': 'x86'}
LABEL = {'N': '原版', 'A': 'CPU 查表', 'E': 'NPU 查表与重排'}
SCENES = {MAIN: '新图', HOT: '重放', MIX: '混跑'}


def render(data, key):
    rows = ['# 异构推理服务初步验证', '',
            f'[复算快照](ops/{key}.json) · [演进计划](../ops/README.md) · [RSI 实验记录](STATUS.md)',
            '', '本地历史实测回放。所有候选保留原版，未连接设备或发布变更。', '',
            '## 服务基线', '',
            '| 引擎与配置 | 平台 | 卡型 | 请求数 | TTFT 中位数 ms | TPOT 中位数 ms/token |',
            '|---|---|---|---:|---:|---:|']
    for x in data['baselines']:
        rows.append(f"| {x['engine']} {x['model']} {x['variant']} | {HOST[x['platform']]} | "
                    f"{x['device']} | {x['n']} | {x['ttft_ms']:.2f} | {x['tpot_ms']:.2f} |")
    rows += ['', '四并发，各次启动内先取中位数，再对三次启动取中位数。SGLang 使用分段图，两端录图档位不同。'
             '卡型不同，跨机差距只作整机观察。两种模型与引擎分开评估。', '',
             '### vLLM-Ascend GDN 候选的正确性', '',
             '按同机同轮比对输出 token。轮次、窗口和首个分歧位置从 1 起算，request_index 沿用原始记录，从 0 起算。', '']
    for x in data['baselines']:
        if 'candidate_exact' not in x:
            continue
        g = data['gdn'][x['platform']]
        times = g['repeatability']
        rows.append(f"- {HOST[x['platform']]} 首字 {x['ttft_ms']:.2f} → {x['candidate_ttft_ms']:.2f} ms，"
                    f"输出一致 {x['candidate_exact']}/{x['n']}。重复输入中出现多种输出的数量为"
                    f"原版 {times['original']['multiple_outputs']}，候选 {times['patched']['multiple_outputs']}。")
        for d in g['differences']:
            rows.append(f"  - 第 {d['restart']} 对启动，第 {d['window']} 个窗口，"
                        f"request_index {d['request_index']}，第 {d['first_token']} 个 token 首次不同。")
    rows += ['', '## MiniCPM-o 4.5 · SGLang-Omni', '',
             '鲲鹏单卡，1152×768，八轮。新图、重放各四并发。混跑每轮含四图和一长一短两条文本。'
             'TTFT 取图或混跑短文本，TPOT 取图或并行长文本。', '',
             '| 场景 | 路径 | TTFT 均值 / P95 ms | TPOT 均值 ms/token | 该角色达标 | 全波次达标 | 每卡达标请求/s |',
             '|---|---|---:|---:|---:|---:|---:|']
    for scene, label in SCENES.items():
        group = data['omni'][scene]
        for tag in 'NAE':
            s = group['A']['baseline'] if tag == 'N' else group[tag]['candidate']
            first = s['roles']['short' if scene == MIX else 'image']
            tpot = s['roles']['long' if scene == MIX else 'image']['mean_ms']['tpot']
            rows.append(f"| {label} | {LABEL[tag]} | {first['mean_ms']['ttft']:.2f} / {first['p95_ms']['ttft']:.2f} | "
                        f"{tpot:.2f} | {first['passed']}/{first['n']} | {s['passed']}/{s['requests']} | "
                        f"{s['per_device_slo_requests_s']:.2f} |")
    rows += ['', f"达标阈值采用 **{data['policy']['name']}**。默认值用于说明计算方式，客户目标待定。"
             '按角色逐请求同时满足 TTFT、TPOT 和 E2E。分母为各波首发到最后完成的时长之和，排除波间空闲。'
             '八条短文本的 P95 即样本最大值，不能据此推算稳态容量。', '']
    for role, limit in data['policy']['limits_ms'].items():
        rows.append(f"- {role} 的 TTFT、TPOT、E2E 上限分别为 {limit['ttft']} ms、"
                    f"{limit['tpot']} ms/token、{limit['e2e']} ms。")
    new = [modes for k, modes in data['omni'].items() if k.startswith('new/')]
    rows += ['', '新图各路径独立启动一次。重放预先填充缓存。混跑图片使用同源不同裁剪，'
             '不能用混跑记录证明同输入收益。以下按各场景自己的原版对照。', '']
    for tag in 'AE':
        slow = [k[4:] for k, group in data['omni'].items() if k.startswith('new/') and
                group[tag]['candidate']['roles']['image']['mean_ms']['ttft'] >=
                group[tag]['baseline']['roles']['image']['mean_ms']['ttft']]
        count = sum(g[tag]['baseline']['requests'] for g in new)
        matched = count - sum(g[tag]['input_unmatched']+g[tag]['output_mismatches'] for g in new)
        mix = data['omni'][MIX][tag]
        delta = 100*(mix['candidate']['roles']['short']['mean_ms']['ttft'] /
                     mix['baseline']['roles']['short']['mean_ms']['ttft']-1)
        rows.append(f"- {LABEL[tag]} 在 {len(new)} 个尺寸下输入与输出匹配 {matched}/{count}。"
                    f"新图首字未缩短的尺寸有 {'、'.join(slow) or '无'}。混跑短文本首字变化 {delta:+.2f}%，"
                    f"混跑输入未对齐 {mix['input_unmatched']} 条。")
    rows += ['', '## CPU 下发与 NPU 计算重叠', '',
             'SGLang 27B，单请求 257 token 的一次 Prefill 跟踪。各列为 ms。'
             '重叠率的分母为主线程下发。未覆盖量不能当作可节省的时延或硬件占用率。', '',
             '| 平台 | 配置 | 下发 | 计算 | 交集 | 重叠率 | 未覆盖 | 理论下界 |',
             '|---|---|---:|---:|---:|---:|---:|---:|']
    for x in data['traces']:
        ratio = '—' if x['coverage_pct'] is None else f"{x['coverage_pct']:.2f}%"
        rows.append(f"| {HOST[x['platform']]} | {x['graph_mode']} | {x['dispatch_ms']:.2f} | "
                    f"{x['compute_ms']:.2f} | {x['overlap_ms']:.2f} | {ratio} | "
                    f"{x['uncovered_ms']:.2f} | {x['lower_bound_ms']:.2f} |")
    ledger = data['rsi']
    negative = [k for k, v in ledger['priority'].items() if v < 0]
    rows += ['', '## RSI 待复核事项', '',
             f"已按 {ledger['version']} 复算 {len(ledger['events'])} 条反馈，另有 {len(data['online'])} 份在线档案。"
             f"负分方向为 {'、'.join(negative) or '无'}。下列建议按证据缺口生成，需审核后才可登记实验。", '']
    for i, q in enumerate(data['queue'], 1):
        rows.append(f"{i}. **{q['topic']}** · {q['action']}{q['stop']}")
    return '\n'.join(rows)+'\n'


def atomic(path, content):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as f:
        f.write(content)
    os.replace(f.name, path)


def save(root, data):
    folder = root/'runs/ops'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = digest(data)
    out = folder/(key+'.json')
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n'
    if out.exists():
        loop.check(out.read_text() == raw, 'snapshot drift')
    else:
        atomic(out, raw)
    atomic(root/'runs/OPS.md', render(data, key))
    return out


def refresh(root=loop.ROOT, *, source_root=None):
    data = collect(root if source_root is None else source_root, feedback.load(POLICY))
    data['queue'] = review_queue(data)
    # Code runs from this checkout even when the primary tree owns the archives.
    code_root = HERE.parent
    files = [*HERE.glob('*.py'), *(code_root/name for name in
             ('loop.py', 'online.py', 'feedback.py', 'offline.py', 'omni/score.py',
              'omni/local_search.py', 'omni/arrival.py', 'omni/entry_layout.py',
              'omni/short_layout.py'))]
    data['code'] = {str(p.relative_to(code_root)): loop.digest(p) for p in sorted(files)}
    return save(root, data)
