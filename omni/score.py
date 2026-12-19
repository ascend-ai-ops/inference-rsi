"""Recompute mixed workload metrics. This evaluator never promotes a patch."""
import argparse
import hashlib
import json
import math
import re
from pathlib import Path
from statistics import mean

VERSION = 'omni-mixed-v1'
BASE, CPU, DEVICE, BATCH = MODES = ('N', 'A', 'device_lut', 'batch_lut')
PRIMARY = ('short_ttft', 'long_tpot', 'image_ttft', 'image_tpot', 'image_e2e')


def order(n):
    # Balanced positions and immediate predecessors over every four rounds.
    rows = ((0,1,3,2), (1,2,0,3), (3,0,2,1), (2,3,1,0))
    return MODES if n < 0 else tuple(MODES[i] for i in rows[n % 4])


def check(condition, message):
    if not condition:
        raise ValueError(message)


def batches(lines):
    result = []
    for line in lines:
        fields = re.search(r'#new-seq:\s*(\d+),\s*#new-token:\s*(\d+),\s*#cached-token:\s*(\d+)', line)
        check(fields, 'unrecognized prefill counters')
        result.append(tuple(map(int, fields.groups())))
    return result


def validate_wave(w):
    rows, mode = w['rows'], w['mode']
    check(mode in MODES and len(rows) == 6, 'wrong mode or request count')
    check([r['usage']['prompt_tokens'] for r in rows] == [37,22]+[489]*4, 'prompt length drift')
    hits = batches(w['prefill'])
    check(sum(x[2] for x in hits) == 0, 'nonzero KV hit')
    check(sum(x[0] for x in hits) == 6 and sum(x[1] for x in hits) == 2015,
          'incomplete prefill log or foreign workload')
    for row in rows:
        check(row['items'] and row['finish'] in ('stop', 'length') and row['rid'], 'incomplete response')
        stamps = [row['start']] + [a for a,_ in row['items']] + [row['end']]
        check(stamps == sorted(stamps) and stamps[0] < stamps[1] < stamps[-1], 'invalid timing')
        check(row['usage']['completion_tokens'] > 1, 'TPOT undefined')
        check(re.fullmatch('[a-f0-9]{64}',row['sha']), 'invalid input digest')
    long, short = rows[:2]
    check(long['usage']['completion_tokens'] == 64, 'long text did not run to 64 tokens')
    start = min(r['start'] for r in rows[2:])
    end = max(r['end'] for r in rows[2:])
    if w['n'] >= 0:
        check(max(abs(r['start']-r['target']) for r in rows) <= 10_000_000, 'client scheduling jitter >10 ms')
        check(all(short['target']-r['target'] == 90_000_000 for r in rows[2:]), 'arrival order changed')
        check(long['items'][0][0] < start < short['start'] < long['end'], 'no mixed decode overlap')
    cpu = mode in (BASE, CPU)
    check(len(w['events']) == 4, 'missing image events')
    for e in w['events']:
        check(e['mode'] == mode and e['tiles'] == 7, 'incorrect image route')
        check(e['device']=='cpu' if cpu else e['device'].split(':')[0]=='npu', 'incorrect device')
        check(start <= e['start'] < e['end'] <= end, 'image timing outside wave')
        if w['n'] >= 0:
            check(e['end'] < long['end'], 'image processing outlasted background decode')
    check(len(w['cpu']) == (4 if cpu else 0), 'unexpected number of CPU preprocess calls')
    for e in w['cpu']:
        check(e['tag'] == mode and e['calls'] == (7 if mode==CPU else 0), 'CPU lookup route mismatch')
        check(start <= e['start'] < e['end'] <= end, 'CPU timing outside wave')


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def answer(row):
    return (''.join(s for _,s in row['items']), row['finish'], row['usage']['completion_tokens'])


def metrics(w):
    rows = w['rows']
    out = {}
    for name, group in [('long', rows[:1]), ('short', rows[1:2]), ('image', rows[2:])]:
        first = [r['items'][0][0] for r in group]
        out[name+'_ttft'] = mean(f-r['start'] for f,r in zip(first,group))/1e6
        out[name+'_e2e'] = mean(r['end']-r['start'] for r in group)/1e6
        out[name+'_tpot'] = mean((r['end']-f)/(r['usage']['completion_tokens']-1)
                                 for f,r in zip(first,group))/1e6
    out['image_call'] = mean(e['end']-e['start'] for e in w['events'])/1e6
    out['mix_tokens_per_s'] = sum(r['usage']['completion_tokens'] for r in rows)*1e9 / (
        max(r['end'] for r in rows) - rows[0]['start'])
    stamps = w.get('short_stages', {})
    for k, a, b in (
        ('short_wait','preprocessing.stage_dispatch','preprocessing.preprocess_start'),
        ('short_queue','None.scheduler_queue_enter','None.scheduler_prefill_start'),
        ('short_prefill','None.scheduler_prefill_start','None.scheduler_prefill_end')
    ):
        if a in stamps and b in stamps:
            check(rows[1]['start'] <= stamps[a] <= stamps[b] <= rows[1]['end'], 'invalid short stages')
            out[k] = (stamps[b]-stamps[a])/1e6
    return out


def evaluate(cfg, waves):
    rounds = cfg['rounds']
    check(cfg['version']==VERSION and cfg['size']==[1152,768] and cfg['delay_ms']==90
          and cfg['warmups_per_mode']==1 and cfg['images'] in ('assets','synthetic'), 'protocol drift')
    check(1<=rounds<=16, 'unsupported rounds')
    expected = [(n,mode) for n in range(-1,rounds) for mode in order(n)]
    check([(w['n'],w['mode']) for w in waves]==expected, 'incomplete or out-of-order trial')
    inputs, hashes, mismatches, ids, seen = {}, {}, [], set(), set()
    records = {m:[] for m in MODES}
    for w in waves:
        validate_wave(w)
        n,mode = w['n'],w['mode']
        ids.update(r['rid'] for r in w['rows'])
        sha = [r['sha'] for r in w['rows']]
        if n not in inputs:
            check(len(set(sha[2:]))==4 and seen.isdisjoint(sha[2:]), 'duplicate images')
            seen.update(sha[2:])
            inputs[n]=sha
        check(inputs[n]==sha, 'different requests in paired modes')
        if n<0:
            continue
        hashes[n,mode] = [digest(answer(r)) for r in w['rows']]
        records[mode].append(metrics(w))
    check(len(ids)==len(waves)*6,'reused request IDs')
    for n in range(rounds):
        for m in MODES[1:]:
            for i,(a,b) in enumerate(zip(hashes[n,BASE],hashes[n,m])):
                if a != b:
                    mismatches.append(dict(n=n, mode=m, row=i))
    common = set.intersection(*(set(r) for v in records.values() for r in v))
    modes = {m:{k:mean(r[k] for r in rec) for k in sorted(common)} for m,rec in records.items()}
    comparisons = {}
    for m,b in [(CPU,BASE),(DEVICE,BASE),(BATCH,BASE),(BATCH,DEVICE)]:
        diff = {k:100*(modes[m][k]/modes[b][k]-1)
                for k in sorted(common) if modes[b][k]>0}
        wins = {k:sum(x[k]<y[k] for x,y in zip(records[m],records[b])) for k in PRIMARY}
        comparisons[m+'_vs_'+b] = dict(change_pct=diff, lower_rounds=wins)
    c = comparisons[BATCH+'_vs_'+DEVICE]
    regress = [k for k in PRIMARY if c['change_pct'][k]>0]
    if mismatches:
        status, todo = 'mismatch', '核对输出差异、原版重复性与逐图块数值，禁止采纳。'
    elif rounds<4 or rounds%4:
        status, todo = 'inconclusive', '完成四轮倍数的平衡交错试验。'
    elif regress:
        status, todo = 'regression', '保留反例并拆分上传、同步与调度耗时，核对波动。'
    elif c['lower_rounds']['short_ttft'] != rounds:
        status, todo = 'inconclusive', '短文本 TTFT 未逐轮改善，需扩大独立样本。'
    else:
        status, todo = 'review', '进入人工复核，检查设备时间线、跨机差异与留出样本。'
    return dict(status=status, next=todo, rounds=rounds, protocol=cfg, modes=modes, comparisons=comparisons,
                objective='batch_lut_vs_device_lut', regressions=regress, mismatches=mismatches,
                cache_hits=0, valid_output=not mismatches, auto_promote=False,
                workload=digest([VERSION,inputs]), output_hashes={m:digest([hashes[n,m] for n in range(rounds)]) for m in MODES},
                records=records, units='ms, ms/token for tpot, tokens/s for mix_tokens_per_s',
                p95_round={m:{k:sorted(v[k] for v in rec)[math.ceil(.95*rounds)-1]
                              for k in PRIMARY} for m,rec in records.items()})


def invalid(exc):
    return dict(status='invalid', error=f'{type(exc).__name__}: {exc}', auto_promote=False,
                next='修复采集、输入或缓存条件后另开目录复跑。')


def write(folder, result):
    tmp = folder / 'score.json.tmp'
    tmp.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    tmp.replace(folder / 'score.json')


def report(folder):
    try:
        cfg = json.loads((folder/'bench.json').read_text())
        waves = [json.loads(line) for line in (folder/'mixed.raw').read_text().splitlines()]
        result = evaluate(cfg, waves)
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
        result = invalid(exc)
    write(folder,result)
    print(json.dumps({k:result[k] for k in ('status','next','error','modes') if k in result},ensure_ascii=False))
    return int(result['status']=='invalid')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dir', required=True, type=Path)
    raise SystemExit(report(parser.parse_args().dir))
