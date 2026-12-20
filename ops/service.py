"""Compare matched service waves. No model calls, deployment or RSI rewards."""
import math
import re
from collections import defaultdict
from statistics import mean

from loop import check
from . import stream_timing
from .placement import memory_floor, replica_requirements

METRICS = ('ttft', 'tpot', 'e2e')


def holdout_requirements(policy):
    minimum = policy.get('min_holdout_windows', 2)
    check(type(minimum) is int and minimum >= 2, 'invalid minimum holdout count')
    tracked = policy.get('track_attempts', False)
    check(type(tracked) is bool and (not tracked or 'holdout_schedule' in policy),
          'attempt tracking requires a holdout schedule')
    if 'holdout_schedule' not in policy:
        return minimum, None
    schedule = policy['holdout_schedule']
    check(isinstance(schedule, list) and len(schedule) >= minimum
          and all(isinstance(k, str) and re.fullmatch('[0-9a-f]{64}', k) for k in schedule)
          and len(set(schedule)) == len(schedule), 'invalid holdout schedule')
    return minimum, schedule


def validate_policy(policy):
    check(isinstance(policy['name'], str) and policy['name'].strip(), 'missing SLO name')
    check(type(policy.get('require_numa', False)) is bool, 'invalid NUMA requirement')
    check(type(policy.get('require_device_ids', False)) is bool, 'invalid device ID requirement')
    memory_floor(policy)
    replica_requirements(policy)
    holdout_requirements(policy)
    tolerance = policy.get('arrival_tolerance_ns', 0)
    check(type(tolerance) is int and tolerance >= 0, 'invalid arrival tolerance')
    check(policy['limits_ms'], 'missing SLOs')
    for role, bounds in policy['limits_ms'].items():
        check(isinstance(role, str) and role and set(bounds) == set(METRICS), 'invalid SLO')
        check(all(type(x) in (int, float) and math.isfinite(x) and x > 0
                  for x in bounds.values()), 'invalid SLO limit')
    stream_timing.validate_policy(policy)


def times(row):
    start, first, end = (row[k] for k in ('start_ns', 'first_ns', 'end_ns'))
    check(all(type(t) is int for t in (start, first, end)) and 0 <= start < first < end,
          'invalid nanosecond timestamps')
    tokens = row['tokens']
    check(type(tokens) is int and tokens > 1, 'undefined TPOT')
    return dict(ttft=(first-start)/1e6, tpot=(end-first)/(tokens-1)/1e6, e2e=(end-start)/1e6)


def summarize(waves, policy, devices):
    """Measured windows only. Count each concurrent wave's wall time exactly once."""
    validate_policy(policy)
    check(type(devices) is int and devices > 0, 'invalid device count')
    check(waves and waves[0], 'empty sample')
    roles = [r['role'] for r in waves[0]]
    by_role = defaultdict(list)
    stream_limits = policy.get('stream_limits_ns', {})
    seen = set()
    elapsed = passed = count = tokens = 0
    prev = 0
    for wave in waves:
        check([r['role'] for r in wave] == roles, 'request role/count drift')
        for row in wave:
            rid, role = row['id'], row['role']
            check(isinstance(rid, str) and rid and rid not in seen, 'duplicate or missing request id')
            seen.add(rid)
            check(row.get('failed', False) is False and row.get('error') is None,
                  'failed request')
            check(row['finish'] in ('stop', 'length'), 'failed or incomplete request')
            for key in ('input', 'output'):
                check(isinstance(row[key], str) and row[key].strip(), 'missing digest')
            sample = times(row)
            limits = policy['limits_ms'][role]
            sample['pass'] = all(sample[k] <= limits[k] for k in METRICS)
            bounds = stream_limits.get(role, {})
            observed = stream_timing.observation(row, bounds)
            if bounds:
                sample['stream'] = observed
                sample['pass'] &= all(observed[k+'_ns'] <= limit for k, limit in bounds.items())
            by_role[role].append(sample)
            count += 1
            passed += int(sample['pass'])
            tokens += row['tokens']
        start = min(r['start_ns'] for r in wave)
        check(start >= prev, 'overlapping or unordered waves')
        prev = max(r['end_ns'] for r in wave)
        elapsed += prev-start
    seconds = elapsed/1e9
    groups = {}
    for role, samples in by_role.items():
        n = len(samples)
        groups[role] = dict(n=n, passed=sum(x['pass'] for x in samples),
                            mean_ms={k: mean(x[k] for x in samples) for k in METRICS},
                            p95_ms={k: sorted(x[k] for x in samples)[math.ceil(.95*n)-1]
                                    for k in METRICS})
        if role in stream_limits:
            groups[role]['stream'] = stream_timing.summarize(
                [x['stream'] for x in samples], stream_limits[role])
    return dict(requests=count, rounds=len(waves), passed=passed, seconds=seconds,
                requests_s=count/seconds, output_tokens_s=tokens/seconds,
                slo_requests_s=passed/seconds, per_device_slo_requests_s=passed/seconds/devices,
                device_seconds_per_pass=devices*seconds/passed if passed else None,
                roles=groups)


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-fA-F]{64}', value) is not None


def _same_value(left, right):
    # Legacy wave files also accept opaque, case-sensitive input/output labels.
    return left == right or (valid_digest(left) and valid_digest(right) and left.lower() == right.lower())


def compare(base, candidate, policy, devices):
    """A warning is a reason to retest. It is not a significance test."""
    a, b = (summarize(w, policy, devices) for w in (base, candidate))
    check(len(base) == len(candidate), 'unpaired rounds')
    unmatched = mismatch = 0
    for x, y in zip(base, candidate):
        check([r['role'] for r in x] == [r['role'] for r in y], 'unpaired requests')
        for u, v in zip(x, y):
            if not _same_value(u['input'], v['input']):
                unmatched += 1
            elif (not _same_value(u['output'], v['output'])
                  or u['tokens'] != v['tokens'] or u['finish'] != v['finish']):
                mismatch += 1
    warnings = []
    for role, ref in a['roles'].items():
        alt = b['roles'][role]
        for stat in ('mean_ms', 'p95_ms'):
            for metric in METRICS:
                if alt[stat][metric] > ref[stat][metric]:
                    warnings.append(f'{role}.{stat}.{metric}')
        if 'stream' in alt:
            for metric in stream_timing.METRICS:
                if alt['stream'][metric]['over_limit']:
                    # The baseline must clear the same bound before attributing a regression.
                    code = 'stream_control' if ref['stream'][metric]['over_limit'] else 'stream_slo'
                    warnings.append(f'{code}:{role}:{metric}')
        if alt['passed'] < ref['passed']:
            warnings.append(f'{role}.slo_count')
    if b['slo_requests_s'] < a['slo_requests_s']:
        warnings.append('slo_requests_s')
    if b['output_tokens_s'] < a['output_tokens_s']:
        warnings.append('output_tokens_s')
    if mismatch:
        state = 'output_mismatch'
    elif unmatched:
        state = 'unmatched'
    elif len(base) < 2 or not b['passed']:
        state = 'insufficient'
    elif warnings:
        state = 'retest'
    else:
        state = 'inspect'
    return dict(state=state, input_unmatched=unmatched, output_mismatches=mismatch,
                warnings=warnings, baseline=a, candidate=b, auto_promote=False)
