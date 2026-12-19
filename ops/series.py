"""Offline audit of a frozen two-engine comparison over multiple holdouts."""
from collections import Counter, defaultdict
import re

from loop import check
from . import contract, pipeline, placement, rehearsal
from .decision import INVALID
from .next_review import suggestion

_KINDS = ('inputs', 'images')


def _members(pair):
    """Read declared identities even when a stream failed. Never export them."""
    def digest(value):
        check(isinstance(value, str) and re.fullmatch('[0-9a-fA-F]{64}', value),
              'invalid sample identity')
        return value.lower()

    members = {k: set() for k in _KINDS}
    try:
        check(isinstance(pair, (tuple, list)) and len(pair) == 2, 'invalid window')
        for bundle in pair:
            check(bundle['documents'], 'empty suite')
            for doc in bundle['documents']:
                records = doc.get('image_cache', [])
                images = {r['id']: r for r in records}
                check(len(records) == len(images) and doc['pairs'], 'ambiguous window')
                for wave in doc['pairs']:
                    for arm in ('baseline', 'candidate'):
                        check(wave[arm], 'empty wave')
                        for row in wave[arm]:
                            key = digest(row['input'])
                            members['inputs'].add(key)
                            if row['role'] == 'image':
                                record = images.pop(row['id'])
                                check(digest(record['input']) == key, 'image binding changed')
                                members['images'].add(digest(record['image_sha256']))
                check(not images, 'unbound images')
    except INVALID:
        return None
    return members


def _overlaps(memberships, entries):
    # Count windows, not occurrences. Neither engine nor the first window
    # gets credit for a sample that appears in a different holdout.
    conflicts = {}
    for kind in _KINDS:
        counts = Counter(key for m in memberships if m is not None for key in m[kind])
        shared = {key for key, n in counts.items() if n > 1}
        conflicts[kind] = len(shared)
        for members, entry in zip(memberships[1:], entries):
            if members is not None:
                entry['overlap'][kind] = len(members[kind] & shared)
    return conflicts


def _collect(evaluations, profiles, inventories, policy):
    # Keep offsets and inventory bounds, not the original responses.
    for side, (_, docs) in zip(('left', 'right'), evaluations):
        for doc in docs:
            scene = doc['service']['scenario']
            profiles[scene].append(contract.arrival_profile(doc['pairs']))
            inventories[side].append(placement.inventory(doc['service'], doc['nodes'], policy))


def _constraints(result, profiles, inventories, policy):
    for scene in sorted(profiles):
        stats = contract.arrival_stats(policy, *profiles[scene])
        result['arrival'][scene] = stats
        if stats['over_limit']:
            result['reasons'].append('series_arrival_mismatch:' + scene)
            result['suggestion'] = suggestion('arrival_schedule')
    for side, snapshots in inventories.items():
        nodes, blocker = placement.intersect(snapshots)
        capacity = placement.replica_capacity(nodes, {'target_replicas': 1, **policy})
        if blocker:
            capacity['blocker'] = blocker
        result['capacity'][side] = capacity
        if capacity['blocker']:
            result['reasons'].append(side + ':' + capacity['blocker'])
            result['suggestion'] = result['suggestion'] or suggestion('capacity')


def assess(initial, holdouts, frozen, policy):
    """Replay every submitted pair, keeping all blocked and invalid windows."""
    first, original = rehearsal._prepare(initial, frozen, policy)
    entries, reasons = [], []
    minimum = policy.get('min_holdout_windows', 2)
    check(type(minimum) is int and minimum >= 2, 'invalid minimum holdout count')
    result = dict(schema='ops-series-v1', source=original['source'], state='hold', auto_promote=False,
                  initial_parity_sha256=pipeline.fingerprint(original), policy_sha256=original['policy_sha256'],
                  min_holdout_windows=minimum, windows=entries, reasons=reasons,
                  disjoint_reviews=None, arrival={}, capacity={}, suggestion=None)
    profiles = defaultdict(list)
    inventories = {'left': [], 'right': []}
    if original['state'] == 'matched':
        _collect(first, profiles, inventories, policy)
    else:
        reasons.append('initial_blocked')
    memberships = [_members(initial)]
    for index, pair in enumerate(holdouts, 1):
        members = _members(pair)
        memberships.append(members)
        entry = dict(index=index, pair_sha256=pipeline.fingerprint(pair),
                     overlap={} if members is not None else None)
        entries.append(entry)
        try:
            report, evaluations = rehearsal._window(first, original, pair, policy)
        except INVALID:
            # A broken capture remains bound to this series. Continue with
            # subsequent windows instead of selecting only successful runs.
            entry.update(state='invalid', reasons=['invalid_window'], engines={}, topic='evidence')
            continue
        entry.update(state=report['state'], reasons=report['reasons'],
                     rehearsal_sha256=pipeline.fingerprint(report),
                     topic=report['suggestion']['topic'] if report['suggestion'] else None,
                     engines={k: dict(state=v['state'], reasons=v['reasons'])
                              for k, v in report['engines'].items()})
        if report['state'] == 'manual_review':
            _collect(evaluations, profiles, inventories, policy)

    conflicts = _overlaps(memberships, entries)
    result['shared_samples'] = conflicts
    result['manual_reviews'] = sum(w['state'] == 'manual_review' for w in entries)
    if any(m is None for m in memberships):
        reasons.append('incomplete_sample_evidence')
    else:
        result['disjoint_reviews'] = sum(w['state'] == 'manual_review' and not any(w['overlap'].values())
                                         for w in entries)
    if len(entries) < minimum:
        reasons.append('insufficient_windows')
    if any(w['state'] == 'invalid' for w in entries):
        reasons.append('invalid_window')
    if any(w['state'] == 'hold' for w in entries):
        reasons.append('window_blocked')
    reasons.extend('reused_' + kind for kind in _KINDS if conflicts[kind])
    if reasons:
        result['suggestion'] = original['suggestion'] or suggestion(
            'series_samples' if any(conflicts.values()) else 'series_evidence')
        return result
    _constraints(result, profiles, inventories, policy)
    if not reasons:
        result['state'] = 'manual_review'
    return result


def verify(initial, holdouts, frozen, policy, saved):
    computed = assess(initial, holdouts, frozen, policy)
    check(pipeline.fingerprint(computed) == pipeline.fingerprint(saved), 'holdout series drift')
    return computed
