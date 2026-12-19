"""Engine-neutral input for paired waves collected under a single fixed setup."""
from loop import check
from .service import compare
from . import cache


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


def fit(service, nodes):
    """Bound replica count by reserved cores and identical cards in one domain."""
    plans = []
    seen = set()
    for node in nodes:
        name = node['node']
        check(isinstance(name, str) and name and name not in seen, 'invalid or duplicate node')
        seen.add(name)
        for k in ('free_cores', 'free_devices'):
            check(type(node[k]) is int and node[k] >= 0, 'invalid resource count')
        matched = all(service[k] == node[k] for k in ('device', 'platform'))
        replicas = min(node['free_cores']//service['cores'],
                       node['free_devices']//service['devices']) if matched else 0
        plans.append(dict(node=name, resource_upper_bound=replicas, platform_match=matched))
    return plans
