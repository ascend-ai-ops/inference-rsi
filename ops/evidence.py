"""Cross-engine replay, protocol controls and the local RSI review queue."""
from collections import defaultdict

import feedback
import loop
from omni.score import digest
from . import history, overlap
from .omni_replay import historical, verified_online, MIX
from .service import compare


def vllm(research, platform, policy):
    pairs = history.vllm_pairs(research, platform)
    variants = []
    unstable = {}
    for side, name in enumerate(('original', 'patched')):
        outputs = defaultdict(set)
        waves = []
        for rep, pair in enumerate(pairs):
            batch = []
            for i, r in enumerate(pair[side]):
                start = r['request_begin_monotonic_ns']
                stamps = r['chunk_arrival_ms']
                key, value = digest(r['input_ids']), digest(r['token_ids'])
                outputs[key].add(value)
                batch.append(dict(id=f'{rep}-{i}', role='text', input=key, output=value,
                                  finish=r['finish_reason'], tokens=len(r['token_ids']),
                                  start_ns=start, first_ns=start+round(stamps[0]*1e6),
                                  end_ns=start+round(stamps[-1]*1e6)))
                if len(batch) == 4:
                    waves.append(batch)
                    batch = []
            loop.check(not batch, 'partial vLLM batch')
        variants.append(waves)
        unstable[name] = dict(unique_inputs=len(outputs),
                              multiple_outputs=sum(len(s)>1 for s in outputs.values()))
    mismatches = []
    for rep, (base, patch) in enumerate(pairs, 1):
        for idx, (x, y) in enumerate(zip(base, patch)):
            pos = next((j for j, (a, b) in enumerate(zip(x['token_ids'], y['token_ids']), 1)
                        if a != b), None)
            if pos is not None:
                mismatches.append(dict(restart=rep, window=idx//16+1,
                                       request_index=x['request_index'], first_token=pos))
    return dict(compare(*variants, policy, 1), repeatability=unstable, differences=mismatches)


def collect(root, policy):
    research = root.parents[1]
    db = root/'archive'
    baselines = history.baselines(research)
    path = history.SGLANG/'pipeline-states.jsonl'
    steps = overlap.load(research/path)
    loop.check(len(steps) == 4 and {(s['platform'], s['graph_mode']) for s in steps} ==
               {(p, m) for p in history.HOSTS for m in ('baseline','piecewise')}
               and all(s['step'] == 'step[EXTEND bs=1 toks=257]' for s in steps),
               'incomplete or unexpected profile set')
    files = {str(path), *(name for entry in baselines for name in entry['source'])}
    inputs = {k: loop.digest(research/k) for k in sorted(files)}
    omni = historical(root, policy)
    inputs['1216-omni/manifest.json'] = loop.digest(db/'1216-omni/manifest.json')
    gdn = {p: vllm(research, p, policy) for p in history.HOSTS}
    for entry in baselines:
        if 'candidate_exact' in entry:
            result = gdn[entry['platform']]
            loop.check(result['output_mismatches'] == entry['n']-entry['candidate_exact']
                       and not result['input_unmatched'], 'GDN output evidence drift')
    credits = feedback.ledger(db, source_root=root)
    # Preserve the original RSI verdict if the additional Ops parser fails.
    online = {}
    for p in sorted(db.glob('*/record.json')):
        if feedback.load(p).get('kind') == 'online':
            folder = p.parent
            try:
                online[folder.name] = verified_online(folder, policy)
            except (ValueError, KeyError, IndexError, TypeError, OSError, ArithmeticError, AttributeError):
                online[folder.name] = dict(status='ops_unavailable')
    for run in sorted({e['run'] for e in credits['events']} | set(online)):
        inputs[run+'/manifest.json'] = loop.digest(db/run/'manifest.json')
    return dict(schema='ops-replay-v1', policy=policy, inputs=inputs, baselines=baselines,
                traces=steps, omni=omni, gdn=gdn, online=online, rsi=credits,
                auto_promote=False)


def review_queue(data):
    """One falsifiable check per evidence gap. Does not submit or approve trials."""
    queue = []

    def add(topic, evidence, action, stop, resource):
        queue.append(dict(topic=topic, evidence=evidence, action=action, stop=stop,
                          resource=resource, approval='required'))

    online = data['online']
    if any(r['status'] == 'invalid' for r in online.values()):
        add('collection', 'online', '检查采集失败的归档和设备校验，再恢复同一任务。',
            '未通过原始波次复验时维持零分。', 'offline')
    if any(r['status'] == 'ops_unavailable' for r in online.values()):
        add('ops-parser', 'online', '检查原始请求及跨轮时间戳，区分 RSI 评分与服务复算。',
            '服务复算成功前不做容量或发布判断。', 'offline')
    if any(r['state'] == 'output_mismatch' for r in data['gdn'].values()):
        add('gdn-repeatability', 'gdn', '固定输入和启动顺序，分别复测原版与候选，在首个分歧 token 处核对 logits。',
            '原版本身不稳定时暂停补丁归因。逐条核对前不采纳。', 'paired-hosts')
    if any(r.get('status') == 'mismatch' for r in online.values()):
        add('omni-output', 'online', '复核路径选择、停止原因及每个图块的输出。',
            '有分歧时先修复正确性。', 'offline')
    elif online:
        valid = [r for r in online.values() if r['status'] not in ('invalid', 'ops_unavailable')]
        if valid:
            blocked = any(r['status'] != 'review' or r['batch_vs_device']['state'] != 'inspect'
                          for r in valid)
            add('omni-review', 'online',
                '先复查退化波次、短文本等待及队列。' if blocked else '核对两机配置和未参与选型的独立负载。',
                '实机原始评分或服务约束未通过时保留原版。', 'offline')
    else:
        mixed = data['omni'][MIX]['E']
        if mixed['input_unmatched'] or mixed['warnings']:
            add('npu/batch', MIX, '按现有 Omni 协议复测同图混跑。仅改变逐块或合并上传，固定后续查表与重排。',
                '8 轮短文本首字未逐轮缩短，或图片、长文本退化时保留原版。', 'single-npu')
    for s in data['traces']:
        if s['platform'] == 'kp' and s['graph_mode'] == 'piecewise' and s['uncovered_ms'] > 0:
            add('dispatch-overlap', s['trace'], '用相同分段图采集并发 1 和 4，分别核对首段前、段间和收尾的未覆盖下发。',
                '无探针服务复测未改善时，不折算 TTFT 收益。', 'single-npu')
    return queue
