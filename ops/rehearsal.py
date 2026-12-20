"""Combine two engine comparisons with both independent holdout rehearsals."""
from loop import check
from . import contract, parity, pipeline, rollout, schedule
from .decision import INVALID
from .next_review import suggestion


def _arrivals(evaluations, policy):
    # The four pairwise comparisons do not constrain the two diagonals.
    # Recompute the range over every arm instead of combining partial maxima.
    profiles = {}
    for _, docs in evaluations:
        for doc in docs:
            scene = doc['service']['scenario']
            profiles.setdefault(scene, []).append(contract.arrival_profile(doc['pairs']))
    return {name: contract.arrival_stats(policy, *profiles[name]) for name in sorted(profiles)}


def rehearse(initial, holdout, frozen, policy):
    """Recompute from raw suites. Each pair is ordered left, right in both windows."""
    first, original = _prepare(initial, frozen, policy)
    return _window(first, original, holdout, policy)[0]


def _prepare(initial, frozen, policy):
    """Recompute the immutable reference pair once for the entire series."""
    check(isinstance(initial, (list, tuple)) and len(initial) == 2, 'expected two engines per window')
    first = [pipeline.evaluate_documents(bundle, policy) for bundle in initial]
    original = parity._compare(*first, policy)
    check(pipeline.fingerprint(original) == pipeline.fingerprint(frozen), 'initial parity drift')
    return first, original


def _engine_summary(plan):
    result = dict(state=plan['state'], reasons=plan['reasons'], plan_sha256=pipeline.fingerprint(plan))
    if 'holdout_stream' in plan:
        result['holdout_stream'] = plan['holdout_stream']
    return result


def _valid_digests(evaluation):
    return all(parity.valid_digests(row) for doc in evaluation[1] for wave in doc['pairs']
               for arm in ('baseline', 'candidate') for row in wave[arm])


def _partial(first, original, policy, side, expected, bundle, *, evaluated=None):
    """One completed engine can raise a local alarm but never establish parity."""
    before = first[0 if side == 'left' else 1]
    members, digest = schedule.observe_single(bundle)
    summary = dict(state='hold', requests_sha256=digest, engines={}, reasons=[])

    def block(code):
        summary['reasons'].append(code)
        return members, summary

    if original['state'] != 'matched':
        return block('initial_blocked')
    if digest is None:
        return block('partial_missing_inputs')
    if digest != expected:
        return block('partial_schedule_mismatch')
    if bundle.get('source') != original['source']:
        return block('source_mismatch')
    try:
        engine = before[0]['review']['service']['engine']
        if any(doc['service']['engine'] != engine for doc in bundle['documents']):
            return block('partial_engine_mismatch')
        after = evaluated if evaluated is not None else pipeline.evaluate_documents(bundle, policy)
        if evaluated is None and not _valid_digests(after):
            return block('partial_invalid_digest')
        plan = rollout._plan(before, policy, after)
    except INVALID:
        summary['state'] = 'invalid'
        return block('invalid_partial_capture')
    summary['engines'][side] = _engine_summary(plan)
    if plan['state'] != 'manual_review':
        summary['reasons'].append(side + ':' + plan['state'])
    return members, summary


def _window(first, original, holdout, policy, *, expected=None):
    """Return the redacted result and local observations for whole-series joins."""
    check(isinstance(holdout, (list, tuple)) and len(holdout) == 2, 'expected two engines per window')
    digest = pipeline.fingerprint(original)
    reasons = []
    result = dict(schema='ops-rehearsal-v1', source=original['source'], state='hold',
                  auto_promote=False, initial_parity_sha256=digest, policy_sha256=original['policy_sha256'],
                  holdout_inputs_sha256=[pipeline.fingerprint(b) for b in holdout],
                  reasons=reasons, holdout=None, engines={}, arrival={}, suggestion=None)
    if original['state'] != 'matched':
        reasons.extend('initial:' + r for r in original['reasons'])
        result['suggestion'] = original['suggestion']
        return result, None
    if expected is None and any(bundle['source'] != original['source'] for bundle in holdout):
        reasons.append('source_mismatch')
        result['suggestion'] = suggestion('engine_conditions')
        return result, None

    second = []
    for bundle in holdout:
        try:
            if bundle['source'] != original['source']:
                if 'source_mismatch' not in reasons:
                    reasons.append('source_mismatch')
                second.append(None)
                continue
            after = pipeline.evaluate_documents(bundle, policy)
            if expected is not None:
                check(_valid_digests(after), 'invalid capture digest')
            second.append(after)
        except INVALID:
            if expected is None:
                raise
            second.append(None)
    if any(value is None for value in second):
        # Only the valid side may be reviewed against its own registered inputs.
        if reasons:
            result['suggestion'] = suggestion('engine_conditions')
        else:
            result.update(state='invalid', reasons=['invalid_window'], suggestion=suggestion('evidence'))
        for side, bundle, after in zip(('left', 'right'), holdout, second):
            if after is not None:
                _, partial = _partial(first, original, policy, side, expected, bundle, evaluated=after)
                result['engines'].update(partial['engines'])
        return result, None
    observed = parity._compare(*second, policy)
    result['holdout'] = dict(state=observed['state'], parity_sha256=pipeline.fingerprint(observed),
                             scenarios=observed['scenarios'], reasons=observed['reasons'])
    reasons.extend('holdout:' + r for r in observed['reasons'])

    # Keep rollback evidence local to its engine. Do not propagate version
    # labels, node names or a routing decision to the joint result.
    plans = {}
    for side, before, after, bundle in zip(('left', 'right'), first, second, holdout):
        # A blocked off-plan sample cannot justify a local rollback.
        if (expected is not None and after[0]['review']['state'] == 'hold'
                and schedule.observe_single(bundle)[1] != expected):
            plan = dict(state='hold', reasons=['schedule_mismatch'], suggestion=suggestion('series_schedule'))
        else:
            plan = rollout._plan(before, policy, after)
        plans[side] = plan
        result['engines'][side] = _engine_summary(plan)
        if plan['state'] != 'manual_review':
            reasons.append(side + ':' + plan['state'])
    for plan in plans.values():
        if plan['state'] == 'hold':
            result['suggestion'] = plan['suggestion']
            return result, second

    # A matched first window plus two valid local plans establishes the same
    # scene/round/role layout even if holdout outputs differ between engines.
    result['arrival'] = _arrivals(first + second, policy)
    for scene, stats in result['arrival'].items():
        if stats['over_limit']:
            reasons.append('joint_arrival_mismatch:' + scene)
            result['suggestion'] = suggestion('arrival_schedule')
    if reasons:
        alarm = next((p['suggestion'] for p in plans.values() if p['state'] == 'rollback_review'), None)
        result['suggestion'] = result['suggestion'] or alarm or observed['suggestion']
    else:
        result['state'] = 'manual_review'
    return result, second


def verify(initial, holdout, frozen, policy, saved):
    result = rehearse(initial, holdout, frozen, policy)
    check(pipeline.fingerprint(result) == pipeline.fingerprint(saved), 'joint rehearsal drift')
    return result
