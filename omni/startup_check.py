"""Reconstruct signed image startup deltas from the fixed A/A event stream."""
from statistics import median

from omni import position_check
from omni.natural_check import LOADS, Missing, Violation, require


def boundaries(arm):
    image = [(action, ns) for action, lane, _, ns in arm['events'] if lane == 'image']
    return [min(ns for action, ns in image if action == 'put'),
            min(ns for action, ns in image if action == 'start'),
            max(ns for action, ns in image if action == 'publish')]


def reconstruct(pair, row):
    require(type(row) is dict and set(row) == {'group', 'index', 'order', 'first', 'second', 'delta'},
            '阶段记录字段不完整')
    for key, kind in (('group', int), ('index', int), ('order', str)):
        require(type(row[key]) is kind and row[key] == pair[key], '配对或顺序不符')
    for key in ('first', 'second', 'delta'):
        values = row[key]
        require(type(values) is list and len(values) == 3 and all(type(v) is int for v in values),
                '时点和差值必须为整数纳秒')
    first, second = (boundaries(pair[k]) for k in pair['order'].lower())
    require(row['first'] == first and row['second'] == second, '时点与原始事件不符')
    # Difference at each boundary, then difference across boundaries. All arithmetic
    # is signed; the whole-batch delta is checked independently of the stage sum.
    put, start, publish = (later - earlier for earlier, later in zip(first, second))
    delta = [start - put, publish - start, (second[2] - second[0]) - (first[2] - first[0])]
    require(delta[0] + delta[1] == delta[2] and row['delta'] == delta, '分段差或整批差不符')
    return delta


def aggregate(deltas):
    return dict(sums=[sum(column) for column in zip(*deltas)],
                medians=[median(column) for column in zip(*deltas)])


def score(groups):
    require(all(len(group) == 5 for group in groups), '组内顺序样本不完整')
    deltas = [delta for group in groups for delta in group]
    stats = aggregate(deltas)
    before, _, total = stats['sums']
    stats.update(groups=[dict(group=i, **aggregate(group)) for i, group in enumerate(groups, 1)],
                 positive=sum(d[2] > 0 for d in deltas),
                 negative=sum(d[2] < 0 for d in deltas),
                 ties=sum(d[2] == 0 for d in deltas),
                 passed=total > 0 and 2 * before > total)
    return stats


def collect(raw, rows):
    # A rejected execution-position hypothesis does not invalidate the event data.
    original = position_check.collect(raw)
    require(not any(item['errors'] for item in original.values()), '原始输出、边界或调用次数异常')
    require(type(rows) is dict and set(rows) == set(LOADS) and
            all(type(items) is list and len(items) == 50 for items in rows.values()),
            '两类负载均须完整保留50对')
    loads = {}
    for load in LOADS:
        buckets = {order: [[] for _ in range(5)] for order in ('AB', 'BA')}
        for pair, row in zip(raw['loads'][load], rows[load]):
            delta = reconstruct(pair, row)
            buckets[pair['order']][pair['group'] - 1].append(delta)
        loads[load] = {order: score(groups) for order, groups in buckets.items()}
    return loads


def verify(raw, rows):
    try:
        loads = collect(raw, rows)
    except (Missing, Violation) as exc:
        return dict(verdict='undetermined', reason=str(exc), loads={})
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return dict(verdict='undetermined', reason='原始事件或配对记录缺失或异常', loads={})
    failures = []
    for order, stats in loads['7tiles'].items():
        if stats['sums'][2] <= 0:
            failures.append(order + ' 整批净差非正')
        elif not stats['passed']:
            failures.append(order + ' 启动前净差未严格过半')
    if failures:
        return dict(verdict='refuted', reason='七图块 ' + '，'.join(failures), loads=loads)
    return dict(verdict='supported', reason='七图块两种顺序整批净差均为正，启动前净差均严格过半',
                loads=loads)
