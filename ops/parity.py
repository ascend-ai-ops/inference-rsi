"""Offline request parity between two independently reviewed inference engines."""
from collections import Counter

from loop import check
from . import cache, contract, pipeline
from .adapters import STREAM_TIMING
from .next_review import propose, suggestion
from .service import valid_digest

_SHARED = ('model', 'environment', 'platform', 'device', 'cores', 'devices')
_OUTPUT = ('output', 'tokens', 'finish')


def _rows(left, right):
    # Layout and per-engine consistency were checked before joining slots.
    for a, b in zip(left, right):
        arms = ('baseline', 'candidate')
        for arm in arms if a['order'] == 'AB' else reversed(arms):
            for index, (x, y) in enumerate(zip(a[arm], b[arm])):
                yield a['round'], arm, index, x, y


def valid_digests(row):
    return all(valid_digest(row[key]) for key in ('input', 'output'))


def _inputs(x, y, images):
    if x['role'] != y['role']:
        yield 'role'
        return
    if not (valid_digests(x) and valid_digests(y)):
        yield 'invalid_digest'
        return
    if x['input'].lower() != y['input'].lower():
        yield 'input'
    a, b = cache.prefix(x), cache.prefix(y)
    if a is None or b is None:
        yield 'missing_prefix'
    else:
        if a[0] != b[0]:
            yield 'prompt_tokens'
        if a[1] != b[1]:
            yield 'cached_tokens'
    if x['role'] == 'image':
        a, b = images[0][x['id']], images[1][y['id']]
        if a['image_sha256'].lower() != b['image_sha256'].lower():
            yield 'image'
        if (a['lookups'], a['hits']) != (b['lookups'], b['hits']):
            yield 'image_cache'


def _scene(left, right, policy):
    a, b = left['pairs'], right['pairs']
    issues = Counter()
    result = dict(mismatches=issues, compared_requests=0, compared_by_role=Counter(), first_mismatch=None)
    if any(doc.get('timing') != STREAM_TIMING for doc in (left, right)):
        issues['timing'] = 1
    if left['service']['workload'] != right['service']['workload']:
        issues['workload'] = 1
    if (left['service']['concurrency'] != right['service']['concurrency'] or
            len(a) != len(b) or any(x['order'] != y['order'] for x, y in zip(a, b))):
        issues['layout'] = 1
    if issues:
        return result

    # Use the full spread of all four arms, never the difference of two averages.
    arrival = contract.arrival_stats(policy, contract.arrival_profile(a), contract.arrival_profile(b))
    result['arrival'] = arrival
    if arrival['over_limit']:
        issues['arrival'] = arrival['over_limit']
    images = [{r['id']: r for r in doc.get('image_cache', [])} for doc in (left, right)]

    def record(code, number, arm, index):
        issues[code] += 1
        if result['first_mismatch'] is None:
            result['first_mismatch'] = dict(code=code, round=number, arm=arm, slot=index)

    for number, arm, index, x, y in _rows(a, b):
        for code in _inputs(x, y, images):
            record(code, number, arm, index)
    if issues:
        return result
    # An unaligned request can change its concurrent peers. Compare outputs
    # only after the entire scene has passed the input and scheduling checks.
    for number, arm, index, x, y in _rows(a, b):
        result['compared_requests'] += 1
        result['compared_by_role'][x['role']] += 1
        if x['output'].lower() != y['output'].lower():
            record('output', number, arm, index)
        for key in ('tokens', 'finish'):
            if x[key] != y[key]:
                record(key, number, arm, index)
    return result


def compare(left, left_review, right, right_review, policy):
    """Check a fixed pair of reviews. No latency ranking, routing or rewards."""
    first = pipeline.verified_documents(left, policy, left_review)
    second = pipeline.verified_documents(right, policy, right_review)
    return _compare(first, second, policy)


def _compare(left, right, policy):
    """Use two evaluations just recomputed under the same policy."""
    a, first = left
    b, second = right
    reasons = []
    result = dict(schema='ops-parity-v1', state='hold', auto_promote=False,
                  left_review_sha256=pipeline.fingerprint(a), right_review_sha256=pipeline.fingerprint(b),
                  policy_sha256=a['policy_sha256'], source=None, reasons=reasons,
                  scenarios={}, suggestion=None)
    if a['source'] != b['source']:
        reasons.append('source_mismatch')
    else:
        result['source'] = a['source']
    for name, receipt in (('left', a), ('right', b)):
        if receipt['review']['state'] != 'manual_review':
            reasons.append(name + '_blocked')
            if result['suggestion'] is None:
                result['suggestion'] = propose(receipt)
    if reasons:
        if result['suggestion'] is None:
            result['suggestion'] = suggestion('engine_conditions')
        return result

    x, y = a['review'], b['review']
    if x['service']['engine'].strip().casefold() == y['service']['engine'].strip().casefold():
        reasons.append('same_engine')
    if (x['required_scenarios'] != y['required_scenarios'] or
            x['scenarios'].keys() != y['scenarios'].keys()):
        reasons.append('scenario_mismatch')
    reasons.extend('service_mismatch:' + k for k in _SHARED if x['service'][k] != y['service'][k])
    if reasons:
        result['suggestion'] = suggestion('engine_conditions')
        return result

    other = {doc['service']['scenario']: doc for doc in second}
    codes = set()
    for doc in sorted(first, key=lambda d: d['service']['scenario']):
        scene = doc['service']['scenario']
        report = _scene(doc, other[scene], policy)
        result['scenarios'][scene] = report
        codes.update(report['mismatches'])
        reasons.extend(scene + ':' + k for k in sorted(report['mismatches']))
    if reasons:
        topic = 'engine_conditions' if codes.difference(_OUTPUT) else 'engine_output'
        result['suggestion'] = suggestion(topic)
    else:
        result['state'] = 'matched'
    return result


def verify(left, left_review, right, right_review, policy, saved):
    result = compare(left, left_review, right, right_review, policy)
    check(pipeline.fingerprint(result) == pipeline.fingerprint(saved), 'engine parity drift')
    return result
