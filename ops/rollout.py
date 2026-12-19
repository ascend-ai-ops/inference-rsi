"""Offline shadow rehearsal. No service handles, credentials, rewards or writes."""
from collections import Counter, defaultdict
import re

from loop import check
from . import pipeline, placement
from .contract import arrival_profile, arrival_stats
from .next_review import propose, suggestion


def _samples(bundle):
    # Compare actual input digests, independent of request IDs and scenario names.
    ids, images = set(), set()
    profiles = {}
    arrivals = {}
    for raw in bundle['documents']:
        doc = pipeline.normalize(raw)
        service = doc['service']
        pairs = doc['pairs']
        images.update(r['image_sha256'].lower() for r in doc.get('image_cache', []))
        arrivals[service['scenario']] = arrival_profile(pairs)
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
    return ids, profiles, arrivals, images


def plan(bundle, receipt, policy, holdout=None):
    """Verify a frozen review, then ask one question or rehearse a new window."""
    frozen = pipeline.verify(bundle, policy, receipt)
    ref = frozen['review']
    result = dict(schema='ops-plan-v1', source=frozen['source'], auto_promote=False,
                  review_sha256=pipeline.fingerprint(frozen), state='hold', reasons=[],
                  rollback=None, eligible_nodes=[], suggestion=propose(frozen))
    if ref['state'] != 'manual_review':
        result['reasons'] = list(ref['reasons'])
        if 'replica_capacity' in ref:
            result['replica_capacity'] = dict(ref['replica_capacity'], scope='initial')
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

    initial, layout, original_times, images = _samples(bundle)
    later, profile, later_times, later_images = _samples(holdout)
    if profile != layout:
        result['reasons'].append('wave_profile_changed')
    if initial & later:
        result['reasons'].append('reused_input')
    if result['reasons']:
        return result
    result['arrival'] = {scene: arrival_stats(policy, times, later_times[scene])
                         for scene, times in original_times.items()}
    for scene, stats in result['arrival'].items():
        if stats['over_limit']:
            result['reasons'].append('arrival_mismatch:' + scene)
    if result['reasons']:
        result['suggestion'] = suggestion('arrival_schedule')
        return result
    if images & later_images:
        result['reasons'].append('reused_image')
    for scene, data in new['scenarios'].items():
        cache = data['cache']
        if cache.get('profile_sha256') != ref['scenarios'][scene]['cache']['profile_sha256']:
            reason = 'profile_changed' if 'profile_sha256' in cache else cache['state']
            result['reasons'].append(f'cache_{reason}:{scene}')
    if result['reasons']:
        result['suggestion'] = suggestion('cache')
        return result
    if new['state'] == 'hold':
        result.update(suggestion=propose(observed), reasons=list(new['reasons']))
        if any(r.split(':')[0] in placement.BLOCKERS for r in new['reasons']):
            if 'replica_capacity' in new:
                result['replica_capacity'] = dict(new['replica_capacity'], scope='holdout')
            result['suggestion'] = suggestion('capacity')
            return result
        if result['suggestion']['topic'] not in ('slo', 'regression', 'output'):
            return result
    # Receipts deliberately omit device identities. Rejoin all source inventories,
    # including a held window, before attributing drift to a service revision.
    inventories = (placement.inventory(ref['service'], doc['nodes'], policy)
                   for source in (bundle, holdout) for doc in source['documents'])
    common, blocker = placement.intersect(inventories)
    if not blocker:
        capacity = placement.replica_capacity(common, policy)
        if capacity:
            result['replica_capacity'] = dict(capacity, scope='joint')
            blocker = capacity['blocker']
    if blocker:
        result['reasons'].append('node_changed' if blocker == 'no_common_node' else blocker)
        result['suggestion'] = suggestion('capacity')
        return result
    if new['state'] == 'hold':
        result.update(state='rollback_review', rollback=ref['rollback'])
        return result
    result['eligible_nodes'] = common
    result.update(state='manual_review', rollback=ref['rollback'], suggestion=None)
    return result
