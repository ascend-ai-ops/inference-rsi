"""Offline shadow rehearsal. No service handles, credentials, rewards or writes."""
import re

from loop import check
from . import pipeline, placement
from .contract import arrival_profile, arrival_stats
from .next_review import propose, suggestion


def _samples(documents):
    # Canonical first-use positions distinguish same-wave repetition from
    # later reuse, even if every digest occurs the same number of times.
    ids, images, profiles, arrivals = {}, {}, {}, {}
    image_slots, prompts = [], []
    for doc in sorted(documents, key=lambda d: d['service']['scenario']):
        scene = doc['service']['scenario']
        pairs = doc['pairs']
        image_by_id = {r['id']: r['image_sha256'].lower() for r in doc.get('image_cache', [])}
        arrivals[scene] = arrival_profile(pairs)
        slots = []
        for pair in pairs:
            for arm in ('baseline', 'candidate'):
                for row in pair[arm]:
                    value = row['input'].lower()
                    check(re.fullmatch('[0-9a-f]{64}', value), 'expected SHA-256 input')
                    slots.append((row['role'], ids.setdefault(value, len(ids))))
                    prompts.append(row.get('prefix_cache', {}).get('prompt_tokens'))
                    if row['id'] in image_by_id:
                        image = image_by_id[row['id']]
                        image_slots.append(images.setdefault(image, len(images)))
        profiles[scene] = (doc.get('timing'), tuple(p['order'] for p in pairs), slots)
    return dict(inputs=ids.keys(), images=images.keys(), profiles=profiles,
                arrival=arrivals, prompts=prompts, image_slots=image_slots)


def plan(bundle, receipt, policy, holdout=None):
    """Verify a frozen review, then ask one question or rehearse a new window."""
    initial = pipeline.verified_documents(bundle, policy, receipt)
    later = None
    if initial[0]['review']['state'] == 'manual_review' and holdout is not None:
        check(initial[0]['source'] == holdout['source'], 'source mismatch')
        later = pipeline.evaluate_documents(holdout, policy)
    return _plan(initial, policy, later)


def _plan(initial, policy, holdout):
    """Use recomputed documents only. Raw device identities stay local."""
    frozen, documents = initial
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

    observed, later_documents = holdout
    check(frozen['source'] == observed['source'], 'source mismatch')
    new = observed['review']
    result['holdout_sha256'] = pipeline.fingerprint(observed)
    if any(r.startswith('stream_evidence:') for r in new['reasons']):
        result.update(reasons=list(new['reasons']), suggestion=suggestion('stream_evidence'))
        return result
    if (new.get('service') != ref.get('service') or
            new.get('required_scenarios') != ref['required_scenarios'] or
            set(new['scenarios']) != set(ref['scenarios'])):
        result['reasons'] = ['scope_mismatch'] + new['reasons']
        return result

    before, after = _samples(documents), _samples(later_documents)
    if before['profiles'] != after['profiles']:
        result['reasons'].append('wave_profile_changed')
    if before['inputs'] & after['inputs']:
        result['reasons'].append('reused_input')
    if result['reasons']:
        result['suggestion'] = suggestion('holdout_conditions')
        return result
    result['arrival'] = {scene: arrival_stats(policy, times, after['arrival'][scene])
                         for scene, times in before['arrival'].items()}
    for scene, stats in result['arrival'].items():
        if stats['over_limit']:
            result['reasons'].append('arrival_mismatch:' + scene)
    if result['reasons']:
        result['suggestion'] = suggestion('arrival_schedule')
        return result
    if before['images'] & after['images']:
        result['reasons'].append('reused_image')
    for scene, data in new['scenarios'].items():
        cache = data['cache']
        if cache.get('profile_sha256') != ref['scenarios'][scene]['cache']['profile_sha256']:
            reason = 'profile_changed' if 'profile_sha256' in cache else cache['state']
            result['reasons'].append(f'cache_{reason}:{scene}')
    if not result['reasons'] and before['image_slots'] != after['image_slots']:
        result['reasons'].append('image_reuse_changed')
    if result['reasons']:
        result['suggestion'] = suggestion('cache')
        return result
    if before['prompts'] != after['prompts']:
        result['reasons'].append('prompt_profile_changed')
        result['suggestion'] = suggestion('holdout_conditions')
        return result
    if 'stream_limits_ns' in policy:
        for scene, data in new['scenarios'].items():
            stats = {role: dict(baseline=data['baseline']['roles'][role]['stream'], candidate=group['stream'])
                     for role, group in data['candidate']['roles'].items() if 'stream' in group}
            if stats:
                result.setdefault('holdout_stream', {})[scene] = stats
    if new['state'] == 'hold':
        result.update(suggestion=propose(observed), reasons=list(new['reasons']))
        if any(r.split(':')[0] in placement.BLOCKERS for r in new['reasons']):
            if 'replica_capacity' in new:
                result['replica_capacity'] = dict(new['replica_capacity'], scope='holdout')
            result['suggestion'] = suggestion('capacity')
            return result
        if result['suggestion']['topic'] not in ('slo', 'stream_slo', 'regression', 'output'):
            return result
    # Receipts deliberately omit device identities. Rejoin all source inventories,
    # including a held window, before attributing drift to a service revision.
    inventories = (placement.inventory(ref['service'], doc['nodes'], policy)
                   for window in (documents, later_documents) for doc in window)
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
