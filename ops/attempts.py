"""Local, ordered start/outcome evidence for pre-registered holdout attempts."""
from collections import Counter
from copy import deepcopy
import re

from loop import check
from . import pipeline
from .service import holdout_requirements

FAILURES = ('timeout', 'transport', 'cancelled', 'invalid_capture')


def _parse(events, limit):
    """First visits follow the plan. An earlier window may be retried later."""
    check(isinstance(events, list) and events, 'missing attempt events')
    records = []
    highest = 0
    for event in events:
        check(isinstance(event, dict) and len(event) == 1, 'invalid attempt event')
        pending = bool(records) and records[-1]['status'] == 'pending'
        if 'begin' in event:
            window = event['begin']
            check(not pending, 'attempt already pending')
            check(type(window) is int and 1 <= window <= min(limit, highest + 1),
                  'unexpected attempt window')
            highest = max(highest, window)
            records.append(dict(window=window, status='pending'))
        else:
            check(pending, 'outcome without a pending attempt')
            digest = event.get('pair_sha256')
            if 'partial' in event:
                data = event['partial']
                check(isinstance(data, dict) and set(data) == {'completed', 'failure', 'bundle_sha256'}
                      and data['completed'] in ('left', 'right') and data['failure'] in FAILURES
                      and isinstance(data['bundle_sha256'], str)
                      and re.fullmatch('[0-9a-f]{64}', data['bundle_sha256']), 'invalid partial capture')
                missing = 'right' if data['completed'] == 'left' else 'left'
                records[-1].update(status='partial', missing=missing, **data)
            elif 'failure' in event:
                check(event['failure'] in FAILURES, 'unknown capture failure')
                records[-1].update(status='failed', failure=event['failure'])
            else:
                check(isinstance(digest, str) and re.fullmatch('[0-9a-f]{64}', digest),
                      'invalid capture digest')
                records[-1].update(status='captured', pair_sha256=digest)
    return records


def _snapshot(frozen, events):
    body = dict(schema='ops-attempts-v1', initial_parity_sha256=pipeline.fingerprint(frozen),
                events=events)
    return dict(body, checkpoint_sha256=pipeline.fingerprint(body))


def validate(frozen, policy, journal, checkpoint):
    """Check the entire journal against a separately retained checkpoint."""
    _, expected = holdout_requirements(policy)
    check(policy.get('track_attempts') is True and expected, 'attempt tracking not registered')
    check(isinstance(journal, dict), 'missing attempt journal')
    records = _parse(journal.get('events'), len(expected))
    actual = _snapshot(frozen, journal['events'])
    check(actual == journal and actual['checkpoint_sha256'] == checkpoint, 'attempt checkpoint drift')
    return records


def record(frozen, policy, previous=None, *, begin=None, pair=None, failed=None, completed=None):
    """Return a new snapshot. Start before acquisition, then record exactly one outcome."""
    _, expected = holdout_requirements(policy)
    check(policy.get('track_attempts') is True and expected, 'attempt tracking not registered')
    check(frozen['schema'] == 'ops-parity-v1' and frozen['state'] == 'matched'
          and frozen['policy_sha256'] == pipeline.fingerprint(policy), 'invalid attempt anchor')
    events = []
    if previous is not None:
        check(isinstance(previous, dict), 'invalid previous attempt journal')
        validate(frozen, policy, previous, previous.get('checkpoint_sha256'))
        events = deepcopy(previous['events'])
    check(sum(v is not None for v in (begin, pair, failed)) == 1, 'expected one attempt event')
    if completed is not None:
        check(failed in FAILURES and isinstance(completed, (list, tuple)) and len(completed) == 2
              and isinstance(completed[1], dict), 'expected a completed side and failure code')
        side, bundle = completed
        event = dict(partial=dict(completed=side, failure=failed, bundle_sha256=pipeline.fingerprint(bundle)))
    elif pair is not None:
        check(isinstance(pair, (list, tuple)) and len(pair) == 2, 'expected a capture pair')
        event = dict(pair_sha256=pipeline.fingerprint(pair))
    elif begin is not None:
        event = dict(begin=begin)
    else:
        event = dict(failure=failed)
    events = [*events, event]
    _parse(events, len(expected))
    return _snapshot(frozen, events)


def compare(evaluations, seen):
    """Check repeatability and per-engine capture reuse, independent of IDs."""
    outputs, reused = [], []
    for side, (_, docs) in zip(('left', 'right'), evaluations):
        rows = []
        for doc in sorted(docs, key=lambda d: d['service']['scenario']):
            # Each scene can use its own monotonic clock. Preserve gaps
            # between waves while ignoring a shift of the clock origin.
            origin = min(r['start_ns'] for arm in ('baseline', 'candidate')
                         for r in doc['pairs'][0][arm])
            for wave in doc['pairs']:
                for arm in ('baseline', 'candidate'):
                    for slot, row in enumerate(wave[arm]):
                        outcome = (doc['service']['scenario'], wave['round'], arm, slot,
                                   row['output'].lower(), row['tokens'], row['finish'])
                        outputs.append(outcome)
                        times = tuple(row[k] - origin for k in ('start_ns', 'first_ns', 'end_ns'))
                        rows.append((outcome, row['input'].lower(), times, row.get('stream_timing')))
        key = pipeline.fingerprint(rows)
        if key in seen[side]:
            reused.append(side)
        seen[side].add(key)
    return dict(outputs_sha256=pipeline.fingerprint(outputs), reused_engines=reused)


def _group(window, attempts):
    # One logical window regardless of how many times it was captured.
    reasons = []
    if any(a['status'] != 'captured' for a in attempts):
        reasons.append('incomplete_attempt')
    if any(a.get('state') == 'invalid' for a in attempts):
        reasons.append('invalid_attempt')
    if any(a.get('state') == 'hold' and a['status'] == 'captured' for a in attempts):
        reasons.append('attempt_blocked')
    if any(a.get('reused_engines') for a in attempts):
        reasons.append('reused_capture')
    requests = {a['requests_sha256'] for a in attempts if a['status'] == 'captured'}
    if len(requests) > 1:
        reasons.append('attempt_input_drift')
    digest = requests.pop() if len(requests) == 1 else None
    if digest is not None and len({a['outputs_sha256'] for a in attempts if 'outputs_sha256' in a}) > 1:
        reasons.append('attempt_output_drift')
    state = 'manual_review'
    if reasons:
        state = 'invalid' if 'invalid_attempt' in reasons or 'incomplete_attempt' in reasons else 'hold'
    return dict(index=window, requests_sha256=digest, state=state, reasons=reasons, attempts=attempts,
                sample_evidence_complete=all(a['known_samples'] for a in attempts))


def replay(records, pairs, evaluate, partials, evaluate_partial):
    """Bind every pair in capture order. Failed attempts require no fabricated input."""
    pairs, partials = iter(pairs), iter(partials)
    groups, samples = {}, {}
    counts = Counter()
    sentinel = object()
    for index, record in enumerate(records, 1):
        window = record['window']
        items = groups.setdefault(window, [])
        samples.setdefault(window, None)
        item = dict(index=index, attempt=len(items)+1, known_samples=False, **record)
        items.append(item)
        counts[item['status']] += 1
        if item['status'] == 'partial':
            value = next(partials, None)
            check(isinstance(value, (tuple, list)) and len(value) == 2
                  and type(value[0]) is int and value[0] == index
                  and pipeline.fingerprint(value[1]) == item['bundle_sha256'],
                  'missing or changed partial capture at attempt ' + str(index))
            observed, review = evaluate_partial(record, value[1])
        elif item['status'] == 'captured':
            pair = next(pairs, sentinel)
            check(pair is not sentinel and pipeline.fingerprint(pair) == item['pair_sha256'],
                  'missing or changed capture at attempt ' + str(index))
            observed, review = evaluate(pair, item['pair_sha256'], window)
        else:
            continue
        item.update(review)
        if observed is not None:
            # A missing attempt prevents an independence claim, but it must
            # not erase overlaps already identified in the other attempts.
            # One side contributes known conflicts, never full coverage.
            item['known_samples'] = item['status'] == 'captured'
            if samples[window] is None:
                samples[window] = observed
            else:
                for kind, keys in observed.items():
                    samples[window][kind].update(keys)
    check(next(pairs, sentinel) is sentinel, 'unregistered capture pair')
    check(next(partials, sentinel) is sentinel, 'unregistered partial capture')
    entries = [_group(window, items) for window, items in groups.items()]
    stats = dict(total=len(records), retries=len(records)-len(entries),
                 captured=counts['captured'], failed=counts['failed'], pending=counts['pending'])
    if counts['partial']:
        stats['partial'] = counts['partial']
    return entries, list(samples.values()), stats
