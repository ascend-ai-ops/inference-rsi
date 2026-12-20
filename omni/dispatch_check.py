"""Verify the three signed intervals preceding the earliest image start."""
from omni import startup_check
from omni.natural_check import LOADS, Missing, Violation, require


ACTIONS = ('put', 'get', 'dispatch', 'start')


def boundaries(arm):
    # The parent validator has established strict chronological order. These
    # four batch boundaries may belong to different images.
    first = {}
    for action, lane, key, ns in arm['events']:
        if lane == 'image' and action in ACTIONS:
            first.setdefault(action, (ns, key))
    return [first[k][0] for k in ACTIONS], [first[k][1] for k in ACTIONS]


def vector(values, kind):
    return type(values) is list and len(values) == 4 and all(type(v) is kind for v in values)


def reconstruct(pair, old, row):
    require(type(row) is dict and
            set(row) == {'group', 'index', 'order', 'first', 'second', 'ids', 'delta'},
            '分段记录字段不完整')
    for key, kind in (('group', int), ('index', int), ('order', str)):
        require(type(row[key]) is kind and row[key] == pair[key], '配对或顺序不符')
    require(all(vector(row[k], int) for k in ('first', 'second', 'delta')),
            '时点和差值须为四项整数纳秒')
    require(type(row['ids']) is list and len(row['ids']) == 2 and
            all(vector(ids, str) for ids in row['ids']), '图片边界任务标识不完整')
    elapsed, crossed = [], []
    for i, label in enumerate(pair['order'].lower()):
        name = ('first', 'second')[i]
        times, ids = boundaries(pair[label])
        require(row[name] == times and row['ids'][i] == ids, '时点或任务标识与原始事件不符')
        require([times[0], times[-1]] == old[name][:2], '启动边界与上轮记录不符')
        elapsed.append([b - a for a, b in zip(times, times[1:])] + [times[-1] - times[0]])
        crossed.append(ids[2] != ids[3])
    delta = [second - first for first, second in zip(*elapsed)]
    require(row['delta'] == delta and sum(delta[:3]) == delta[3] == old['delta'][0],
            '三段差与原始事件或上轮启动前差不符')
    return delta, crossed


def score(groups, old):
    require(all(len(group) == 5 for group in groups), '组内样本不完整')
    rows = [entry for group in groups for entry in group]
    stats = startup_check.aggregate([delta for delta, _ in rows])
    summaries = []
    for i, group in enumerate(groups, 1):
        summary = startup_check.aggregate([delta for delta, _ in group])
        require(summary['sums'][3] == old['groups'][i - 1]['sums'][0], '分组净差不符')
        summaries.append(dict(group=i, **summary))
    _, _, last, total = stats['sums']
    require(total == old['sums'][0], '启动前净差与上轮不符')
    stats.update(groups=summaries, cross_first=sum(cross[0] for _, cross in rows),
                 cross_second=sum(cross[1] for _, cross in rows),
                 passed=total > 0 and 2 * last > total)
    return stats


def collect(raw, prior, rows):
    previous = startup_check.collect(raw, prior)
    require(type(rows) is dict and set(rows) == set(LOADS) and
            all(type(items) is list and len(items) == 50 for items in rows.values()),
            '两类负载均须完整保留50对')
    loads = {}
    for load in LOADS:
        buckets = {order: [[] for _ in range(5)] for order in ('AB', 'BA')}
        for pair, old, row in zip(raw['loads'][load], prior[load], rows[load]):
            entry = reconstruct(pair, old, row)
            buckets[pair['order']][pair['group'] - 1].append(entry)
        loads[load] = {order: score(groups, previous[load][order])
                       for order, groups in buckets.items()}
    return loads


def verify(raw, prior, rows):
    try:
        loads = collect(raw, prior, rows)
    except (Missing, Violation) as exc:
        return dict(verdict='undetermined', reason=str(exc), loads={})
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return dict(verdict='undetermined', reason='原始事件或配对记录缺失或异常', loads={})
    failures = []
    for order, stats in loads['7tiles'].items():
        if stats['sums'][3] <= 0:
            failures.append(order + ' 启动前净差非正')
        elif not stats['passed']:
            failures.append(order + ' 首次派发至首次开始的净差未严格过半')
    if failures:
        return dict(verdict='refuted', reason='七图块 ' + '，'.join(failures), loads=loads)
    return dict(verdict='supported', reason='七图块两种顺序启动前净差均为正，末段净差均严格过半',
                loads=loads)
