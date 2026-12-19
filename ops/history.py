"""Replay two fixed four-way service archives. baselines() exports aggregates only."""
import json
import math
from pathlib import Path
from statistics import median

from loop import check

SGLANG = Path('sglang-kunpeng-arm/tests/results')
VLLM = Path('kunpeng-x86-inference/collected/gdn1796715627796')
# Host/card mapping and graph capture counts from the host project's baselines.md
# and 00-progress-log.md. These are properties of these recordings only.
HOSTS = {'kp': ('kunpeng', 'arm', '910B2', 58), 'x86': ('intel', 'xeon', '910B2C', 20)}


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _tokens(ids, n):
    return isinstance(ids, list) and len(ids) == n and all(type(t) is int and t >= 0 for t in ids)


def _summary(platform, rounds, files):
    """Each restart has equal weight. n counts requests, not distinct inputs."""
    ttft = [median(r['ttft_ms'] for r in rows) for rows in rounds]
    tpot = [median(r['tpot_ms'] for r in rows) for rows in rounds]
    return dict(platform=platform, device=HOSTS[platform][2], concurrency=4,
                n=sum(map(len, rounds)), rounds=len(rounds), round_ttft_ms=ttft,
                ttft_ms=median(ttft), tpot_ms=median(tpot), source=list(map(str, files)),
                statistic='各次独立启动内取请求中位数，再对三次启动取中位数')


def _sglang(path):
    prefix, _, payload = path.read_text(encoding='utf-8').partition(' ')
    check(prefix == 'HOSTCARD', 'unexpected SGLang archive')
    run = json.loads(payload)
    rows = run['per_request']
    check(run['tag'] == 'e2e' and run['warmup'] == 2 and run['measured_batches'] == 8
          and run['requests_at_once'] == 4 and run['measured'] == len(rows) == 32,
          'incomplete or wrong SGLang workload')
    check(len({r['prompt'] for r in rows}) == len(rows), 'duplicate SGLang prompt')
    result = []
    for r in rows:
        first, end = r['first_token_ms'], r['total_ms']
        check(_positive(first) and _positive(end) and first < end, 'invalid SGLang timing')
        check(r['prompt'] and r['prompt_tokens'] in (62, 63) and r['completion_tokens'] == 16
              and _tokens(r['output_ids'], 16), 'SGLang token count drift')
        result.append(dict(ttft_ms=first, tpot_ms=(end-first)/15, prompt=r['prompt'],
                           output=r['output_ids']))
    # Individual and summary times were rounded separately to hundredths of a ms.
    check(abs(median(r['ttft_ms'] for r in result) - run['first_token_median_ms']) <= .010001,
          'SGLang median drift')
    return result


def _vllm_files(platform, rep, variant):
    folder = VLLM/HOSTS[platform][1]/f'{rep}-{variant}'
    return [folder/f'wave{i}-b4/requests.jsonl' for i in (1, 2)]


def _vllm_window(path):
    rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
    check([r['request_index'] for r in rows] == list(range(16)), 'incomplete vLLM window')
    for r in rows:
        check(_tokens(r['input_ids'], 64) and _tokens(r['token_ids'], 16)
              and r['finish_reason'] == 'length', 'vLLM token count or stop reason drift')
        stamps = r['chunk_arrival_ms']
        check(r['chunk_sizes'] == [1]*16 and len(stamps) == 16 and all(map(_positive, stamps))
              and stamps == sorted(stamps) and stamps[0] == r['ttft_ms']
              and _positive(r['tpot_ms']) and math.isclose((stamps[-1]-stamps[0])/15, r['tpot_ms']),
              'invalid vLLM timing')
    return rows


def vllm_pairs(research: Path, platform: str):
    """In-memory raw rows only. Each side has two 16-request windows of four waves."""
    pairs = []
    for rep in (1, 2, 3):
        sides = []
        for variant in ('original', 'patched'):
            files = _vllm_files(platform, rep, variant)
            check((research/files[0].parents[1]/'complete').is_file(), 'incomplete vLLM restart')
            sides.append([row for f in files for row in _vllm_window(research/f)])
        base, patch = sides
        check([r['input_ids'] for r in base] == [r['input_ids'] for r in patch],
              'unpaired vLLM inputs')
        pairs.append((base, patch))
    return pairs


def baselines(research: Path) -> list[dict]:
    """Recompute from requests, keeping engines, models and configurations separate."""
    result = []
    sglang_reference = vllm_reference = None
    for platform, (host, _, _, captures) in HOSTS.items():
        files = [SGLANG/f'{host}-27b-graph-paired/{i}-graph/c4.jsonl' for i in (2, 4, 6)]
        rounds = [_sglang(research/f) for f in files]
        for rows in rounds:
            identity = [(r['prompt'], r['output']) for r in rows]
            if sglang_reference is None:
                sglang_reference = identity
            check(identity == sglang_reference, 'SGLang inputs or outputs differ')
        result.append(dict(_summary(platform, rounds, files), engine='SGLang',
                           model='Qwen3.8-27B-W8A8', variant='piecewise',
                           limits=f'分段图配置，录图 {captures} 档。两端卡型及档位不同，不能单独归因于 CPU。'))

    for platform in HOSTS:
        pairs = vllm_pairs(research, platform)
        for base, _ in pairs:
            inputs = [r['input_ids'] for r in base]
            if vllm_reference is None:
                vllm_reference = inputs
            check(inputs == vllm_reference, 'vLLM workload drift')
        files = [f for i in (1, 2, 3) for variant in ('original', 'patched')
                 for f in _vllm_files(platform, i, variant)]
        exact = sum(x['token_ids'] == y['token_ids'] for base, patch in pairs
                    for x, y in zip(base, patch))
        candidate = [median(r['ttft_ms'] for r in patch) for _, patch in pairs]
        result.append(dict(_summary(platform, [base for base, _ in pairs], files),
                           engine='vLLM-Ascend', model='Qwen3.5-4B', variant='original',
                           candidate='GDN layout', candidate_exact=exact,
                           candidate_ttft_ms=median(candidate), candidate_round_ttft_ms=candidate,
                           limits='两端卡型不同。64 输入、16 输出，重复请求。候选按同机同轮核对 token，分歧需复查原版重复性。'))
    return result
