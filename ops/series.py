"""Offline audit of a frozen two-engine comparison over multiple holdouts."""
from collections import Counter, defaultdict

from loop import check
from . import attempts, contract, pipeline, placement, rehearsal, schedule
from .service import holdout_requirements
from .decision import INVALID
from .next_review import suggestion

_KINDS = ('inputs', 'images')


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


def assess(initial, holdouts, frozen, policy, *, journal=None, checkpoint=None, partials=None):
    """Replay every submitted pair, keeping all blocked and invalid windows."""
    first, original = rehearsal._prepare(initial, frozen, policy)
    reasons = []
    minimum, expected = holdout_requirements(policy)
    tracked = policy.get('track_attempts', False)
    if tracked:
        records = attempts.validate(original, policy, journal, checkpoint)
        seen = {'left': set(), 'right': set()}
    else:
        check(journal is None and checkpoint is None and partials is None,
              'attempt tracking not registered')
    result = dict(schema='ops-series-v1', source=original['source'], state='hold', auto_promote=False,
                  initial_parity_sha256=pipeline.fingerprint(original), policy_sha256=original['policy_sha256'],
                  min_holdout_windows=minimum, reasons=reasons,
                  disjoint_reviews=None, arrival={}, capacity={}, suggestion=None)
    profiles = defaultdict(list)
    inventories = {'left': [], 'right': []}
    if original['state'] == 'matched':
        _collect(first, profiles, inventories, policy)
    else:
        reasons.append('initial_blocked')

    def evaluate(pair, pair_sha256, index):
        members, digest = schedule.observe(pair, scheduled=expected is not None)
        entry = dict(pair_sha256=pair_sha256)
        if expected is not None:
            entry['requests_sha256'] = digest
        try:
            target = None
            if expected is not None:
                target = expected[index-1] if index <= len(expected) else ''
            report, evaluations = rehearsal._window(first, original, pair, policy, expected=target)
        except INVALID:
            # A broken capture remains bound to this series. Continue with
            # subsequent windows instead of selecting only successful runs.
            entry.update(state='invalid', reasons=['invalid_window'], engines={}, topic='evidence')
            return members, entry
        entry.update(state=report['state'], reasons=report['reasons'],
                     rehearsal_sha256=pipeline.fingerprint(report),
                     topic=report['suggestion']['topic'] if report['suggestion'] else None,
                     engines={k: dict(state=v['state'], reasons=v['reasons'])
                              for k, v in report['engines'].items()})
        if report['state'] == 'manual_review':
            _collect(evaluations, profiles, inventories, policy)
            if tracked:
                entry.update(attempts.compare(evaluations, seen))
        return members, entry

    if tracked:
        def evaluate_partial(record, bundle):
            target = expected[record['window'] - 1]
            return rehearsal._partial(first, original, policy, record['completed'], target, bundle)

        entries, samples, stats = attempts.replay(records, holdouts, evaluate,
                                                 () if partials is None else partials, evaluate_partial)
        result['attempts'] = dict(checkpoint_sha256=checkpoint, **stats)
        if stats.get('partial'):
            result['suggestion'] = suggestion('partial_capture')
        elif any(w['reasons'] for w in entries):
            result['suggestion'] = suggestion('attempt_history')
    else:
        entries, samples = [], []
        for index, pair in enumerate(holdouts, 1):
            members, entry = evaluate(pair, pipeline.fingerprint(pair), index)
            entries.append(dict(index=index, **entry))
            samples.append(members)
    for entry, members in zip(entries, samples):
        entry['overlap'] = {} if members is not None else None
    result['windows'] = entries
    memberships = [schedule.observe(initial)[0], *samples]
    if expected is not None:
        audit = schedule.reconcile(expected, entries)
        result['schedule'] = audit
        if audit['missing'] or audit['mismatched']:
            reasons.append('schedule_mismatch')
            result['suggestion'] = result['suggestion'] or suggestion('series_schedule')
    conflicts = _overlaps(memberships, entries)
    result['shared_samples'] = conflicts
    result['manual_reviews'] = sum(w['state'] == 'manual_review' for w in entries)
    if (any(m is None for m in memberships)
            or any(not w.get('sample_evidence_complete', True) for w in entries)):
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
        result['suggestion'] = original['suggestion'] or result['suggestion'] or suggestion(
            'series_samples' if any(conflicts.values()) else 'series_evidence')
        return result
    _constraints(result, profiles, inventories, policy)
    if not reasons:
        result['state'] = 'manual_review'
    return result


def verify(initial, holdouts, frozen, policy, saved, *, journal=None, checkpoint=None, partials=None):
    computed = assess(initial, holdouts, frozen, policy, journal=journal,
                      checkpoint=checkpoint, partials=partials)
    check(pipeline.fingerprint(computed) == pipeline.fingerprint(saved), 'holdout series drift')
    return computed
