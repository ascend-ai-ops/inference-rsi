"""Offline dispatch coverage from analyze_pipeline_states.py whole-step intervals.

Kernel intervals here exclude transfers. Uncovered dispatch is neither a measure
of device utilization nor a prediction of recoverable service latency.
"""
import json
import math
import re
from pathlib import Path

from loop import check


def _duration(value):
    check(type(value) in (int, float) and math.isfinite(value) and value >= 0,
          'expected a finite nonnegative duration')
    return value


def _diagnose(row):
    check(isinstance(row, dict) and row.get('tag') == 'pipeline-states', 'invalid trace record')
    trace, step = row['trace'], row['step']
    check(all(isinstance(v, str) and v.strip() for v in (trace, step)), 'missing trace or step')
    states = row['whole_step']
    check(isinstance(states, dict), 'missing whole-step states')
    wall = _duration(states['wall_us'])
    duration = _duration(row['step_us'])
    # The profiler adds the duration to a large absolute timestamp. Its
    # floating-point resolution in the archived traces is 0.25 microseconds.
    check(wall > 0 and duration > 0 and abs(duration - wall) <= 0.125, 'step length mismatch')
    if 'launch_thread_busy_us' in states:
        check(_duration(states['launch_thread_busy_us']) <= wall, 'invalid launch duration')

    def column(device):
        return [_duration(states[f'host_{host}_card_{device}_us'])
                for host in ('dispatch', 'blocked', 'python')]

    busy, idle = column('busy'), column('idle')
    compute = sum(busy)
    check(math.isclose(compute + sum(idle), wall, rel_tol=0, abs_tol=1e-6),
          'six states do not partition the step')
    recorded = _duration(states['card_busy_us'])
    check(recorded <= wall and math.isclose(compute, recorded, rel_tol=0, abs_tol=1e-6),
          'kernel duration mismatch')
    overlap, uncovered = busy[0], idle[0]
    dispatch = overlap + uncovered

    # The four known recordings are identified in notes/00-progress-log.md.
    match = re.fullmatch(r'(kunpeng|intel)-27b(-graph)?-cpu-device-trace\.json\.gz', trace)
    platform = mode = 'unknown'
    if match:
        platform = 'kp' if match[1] == 'kunpeng' else 'x86'
        mode = 'piecewise' if match[2] else 'baseline'
    return dict(trace=trace, step=step, platform=platform, graph_mode=mode,
                wall_ms=wall / 1000, dispatch_ms=dispatch / 1000, compute_ms=compute / 1000,
                overlap_ms=overlap / 1000, uncovered_ms=uncovered / 1000,
                coverage_pct=overlap / dispatch * 100 if dispatch else None,
                lower_bound_ms=max(0, dispatch - compute) / 1000)


def load(path: Path) -> list[dict]:
    """Validate the whole file before returning individual profiled steps."""
    rows, seen = [], set()
    with path.open(encoding='utf-8') as src:
        for number, line in enumerate(src, 1):
            try:
                item = _diagnose(json.loads(line))
                key = item['trace'], item['step']
                check(key not in seen, 'duplicate trace step')
                seen.add(key)
                rows.append(item)
            except (KeyError, OverflowError, ValueError) as exc:
                raise ValueError(f'{path.name}:{number}: {exc}') from exc
    check(rows, 'no pipeline steps')
    return rows
