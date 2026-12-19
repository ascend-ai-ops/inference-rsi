"""Client-observed text chunks. Neither transport chunks nor model tokens."""
import math

from loop import check

STREAM_TIMING = 'first_text_to_done'
METRICS = ('max_gap', 'done_tail')


class MissingEvidence(ValueError):
    """An unmeasured interval cannot be treated as a latency violation."""


def validate_policy(policy):
    if 'stream_limits_ns' not in policy:
        return
    roles = policy['stream_limits_ns']
    check(isinstance(roles, dict) and roles and roles.keys() <= policy['limits_ms'].keys(),
          'invalid streaming roles')
    for limits in roles.values():
        check(isinstance(limits, dict) and limits and set(limits).issubset(METRICS)
              and all(type(n) is int and n >= 0 for n in limits.values()),
              'invalid streaming limits')


def observation(row, limits):
    """Check whether the summary can describe a nondecreasing text event clock."""
    if 'stream_timing' not in row:
        if limits:
            raise MissingEvidence('missing text timing')
        return None
    data = row['stream_timing']
    check(isinstance(data, dict) and set(data) == {'text_chunks', 'max_gap_ns', 'done_tail_ns'},
          'invalid text timing fields')
    count, gap, tail = data['text_chunks'], data['max_gap_ns'], data['done_tail_ns']
    duration = row['end_ns'] - row['first_ns']
    check(type(count) is int and count >= 1 and type(tail) is int and 0 <= tail <= duration,
          'invalid text chunk count or tail')
    if count == 1:
        check(gap is None and tail == duration, 'inconsistent single text chunk')
        if 'max_gap' in limits:
            raise MissingEvidence('no interval between text chunks')
    else:
        # All gaps sum to duration - tail, and at least one equals the maximum.
        check(type(gap) is int and 0 <= gap <= duration - tail <= (count - 1) * gap,
              'inconsistent text gaps')
    return data


def summarize(samples, limits):
    """P95 is across requests, using each request's worst gap once."""
    result = dict(text_chunks=sum(s['text_chunks'] for s in samples),
                  single_chunk_requests=sum(s['text_chunks'] == 1 for s in samples))
    for metric in METRICS:
        values = sorted(s[metric+'_ns'] for s in samples if s[metric+'_ns'] is not None)
        limit = limits.get(metric)
        result[metric] = dict(observed=len(values), limit_ns=limit,
                              max_ns=values[-1] if values else None,
                              p95_ns=values[math.ceil(.95*len(values))-1] if values else None,
                              over_limit=sum(n > limit for n in values) if limit is not None else None)
    return result
