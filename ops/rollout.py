"""Offline shadow rehearsal. No service handles, credentials, rewards or writes."""
from collections import Counter, defaultdict
import re

from loop import check
from . import pipeline
from .next_review import propose


def _samples(bundle):
    # Compare actual input digests, independent of request IDs and scenario names.
    ids = set()
    profiles = {}
    for raw in bundle['documents']:
        doc = pipeline.normalize(raw)
        service = doc['service']
        pairs = doc['pairs']
        counts = defaultdict(Counter)
        for pair in pairs:
            for arm in ('baseline', 'candidate'):
                for row in pair[arm]:
                    value = row['input']
                    check(re.fullmatch('[0-9a-fA-F]{64}', value), 'expected SHA-256 input')
                    ids.add(value.lower())
                    counts[arm, row['role']][value.lower()] += 1
        profiles[service['scenario']] = (
            len(pairs), tuple(row['role'] for row in pairs[0]['baseline']),
            {key: sorted(values.values()) for key, values in counts.items()})
    return ids, profiles


def plan(bundle, receipt, policy, holdout=None):
    """Verify a frozen review, then ask one question or rehearse a new window."""
    frozen = pipeline.verify(bundle, policy, receipt)
    ref = frozen['review']
    result = dict(schema='ops-plan-v1', source=frozen['source'], auto_promote=False,
                  review_sha256=pipeline.fingerprint(frozen), state='hold', reasons=[],
                  rollback=None, eligible_nodes=[], suggestion=propose(frozen))
    if ref['state'] != 'manual_review':
        result['reasons'] = list(ref['reasons'])
        return result
    if holdout is None:
        result['state'] = 'await_holdout'
        return result

    check(frozen['source'] == holdout['source'], 'source mismatch')
    observed = pipeline.run(holdout, policy)
    new = observed['review']
    result['holdout_sha256'] = pipeline.fingerprint(observed)
    if (new.get('service') != ref.get('service') or
            new.get('required_scenarios') != ref['required_scenarios'] or
            set(new['scenarios']) != set(ref['scenarios'])):
        result['reasons'] = ['scope_mismatch'] + new['reasons']
        return result

    initial, layout = _samples(bundle)
    later, profile = _samples(holdout)
    if profile != layout:
        result['reasons'].append('wave_profile_changed')
    if initial & later:
        result['reasons'].append('reused_input')
    if result['reasons']:
        return result
    if new['state'] == 'hold':
        result.update(suggestion=propose(observed), reasons=list(new['reasons']))
        if result['suggestion']['topic'] in ('slo', 'regression', 'output'):
            result.update(state='rollback_review', rollback=ref['rollback'])
        return result
    # Conservative capacity across the original observation and the shadow window.
    bounds = {p['node']: p['resource_upper_bound'] for p in ref['eligible_nodes']}
    for item in new['eligible_nodes']:
        name = item['node']
        if name in bounds:
            result['eligible_nodes'].append(dict(node=name, resource_upper_bound=min(
                bounds[name], item['resource_upper_bound'])))
    if not result['eligible_nodes']:
        result['reasons'].append('node_changed')
        return result
    result.update(state='manual_review', rollback=ref['rollback'], suggestion=None)
    return result
