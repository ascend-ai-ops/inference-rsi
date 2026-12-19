"""Engine-neutral input for paired waves collected under a single fixed setup."""
from loop import check
from .service import compare
from .placement import fit as fit  # Public API for single-document callers.
from . import cache, stream_timing


def arrival_profile(pairs):
    """Relative offsets for matched slots in validated waves, in round order."""
    def offsets(wave):
        start = min(row['start_ns'] for row in wave)
        return [row['start_ns'] - start for row in wave]

    return [slot for pair in pairs for slot in
            zip(offsets(pair['baseline']), offsets(pair['candidate']))]


def arrival_stats(policy, *profiles):
    # Use the full range, so two individually tolerated shifts cannot add up.
    check(len({len(p) for p in profiles}) == 1, 'arrival profile size mismatch')
    limit = policy.get('arrival_tolerance_ns', 0)
    worst = exceeded = 0
    for arms in zip(*profiles):
        values = [offset for pair in arms for offset in pair]
        spread = max(values) - min(values)
        worst = max(worst, spread)
        exceeded += int(spread > limit)
    return dict(slots=len(profiles[0]), max_spread_ns=worst,
                over_limit=exceeded, tolerance_ns=limit)


def evaluate(doc, policy):
    check(doc['schema'] == 'ops-waves-v1', 'unsupported format')
    service = doc['service']
    for key in ('engine', 'model', 'platform', 'device', 'workload', 'environment',
                'baseline', 'candidate'):
        check(isinstance(service[key], str) and service[key].strip(), 'missing '+key)
    check(service['baseline'] != service['candidate'], 'identical revisions')
    check(service['scenario'] in ('new', 'replay', 'mixed', 'text'), 'unknown scenario')
    for key in ('concurrency', 'cores', 'devices'):
        check(type(service[key]) is int and service[key] > 0, 'invalid '+key)
    base, candidate, orders = [], [], []
    previous_end = 0
    seen = set()
    for n, pair in enumerate(doc['pairs']):
        check(type(pair['round']) is int and pair['round'] == n and pair['order'] in ('AB', 'BA'), 'invalid pair order')
        orders.append(pair['order'])
        for name, target in [('baseline', base), ('candidate', candidate)]:
            wave = pair[name]
            check(len(wave) == service['concurrency'], 'incomplete wave')
            roles = {r['role'] for r in wave}
            text = {'short', 'long', 'text'}
            if service['scenario'] == 'mixed':
                check('image' in roles and roles & text and roles <= text | {'image'},
                      'expected mixed modalities')
            elif service['scenario'] == 'text':
                check(roles <= text, 'expected text only')
            else:
                check(roles == {'image'}, 'expected images only')
            check(max(r['start_ns'] for r in wave) < min(r['end_ns'] for r in wave),
                  'declared concurrency never reached')
            target.append(wave)
        sequence = (pair['baseline'], pair['candidate'])
        for wave in sequence if pair['order'] == 'AB' else reversed(sequence):
            for row in wave:
                check(row['id'] not in seen, 'reused request id')
                seen.add(row['id'])
                check(row['start_ns'] >= previous_end, 'timestamps contradict AB/BA order')
            previous_end = max(r['end_ns'] for r in wave)
    result = compare(base, candidate, policy, service['devices'])
    if (policy.get('stream_limits_ns', {}).keys() & result['candidate']['roles'].keys()
            and doc.get('timing') != stream_timing.STREAM_TIMING):
        raise stream_timing.MissingEvidence('unknown streaming endpoint')
    arrival = arrival_stats(policy, arrival_profile(doc['pairs']))
    result['arrival'] = arrival
    if arrival['over_limit']:
        result['warnings'].append('arrival_mismatch')
        result['state'] = 'unmatched'
    if not orders or orders.count('AB') != orders.count('BA'):
        result['warnings'].append('unbalanced_order')
        if result['state'] in ('inspect', 'retest'):
            result['state'] = 'insufficient'
    result['cache'] = cache.review(doc)
    if result['cache']['state'] not in ('matched', 'unobserved_text'):
        result['warnings'].append('cache_' + result['cache']['state'])
        if result['state'] in ('inspect', 'retest'):
            result['state'] = 'insufficient'
    return dict(service=service, policy=policy, **result)
