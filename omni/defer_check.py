"""Recompute the matched immediate/deferred A/A check from the event clocks."""
from statistics import median

from omni import ahead_check
from omni.local_search import LOADS as DIMENSIONS
from omni.natural_check import IMAGES, KEYS, LOADS, Missing, Violation, digests, require


def intervals(layout, key, sizes):
    spans = layout[key]
    require(type(spans) is list and len(spans) == len(sizes), '缓冲区块数不符')
    result = []
    for span, size in zip(spans, sizes):
        require(type(span) is list and len(span) == 2 and
                all(type(x) is int for x in span) and span[1] == size,
                '缓冲区地址或字节数不符')
        result.append((span[0], span[0] + size))
    return result


def verify_layout(block, load):
    sizes = [w * h * 3 for _ in IMAGES for w, h in DIMENSIONS[load]]
    output_sizes = [4 * n + 8 for n in sizes]
    inputs = None
    outputs = {}
    for scheme in ('C', 'D'):
        arms = block[scheme]
        require(type(arms) is dict and set(arms) == {'a', 'b'}, '方案缺少对照臂')
        for label, arm in arms.items():
            layout = arm['layout']
            require(type(layout) is dict and set(layout) == {'input', 'output'}, '缓冲布局缺失')
            source = intervals(layout, 'input', sizes)
            dest = intervals(layout, 'output', output_sizes)
            if inputs is None:
                inputs = source
            require(inputs == source, '区块内四臂未共享相同输入')
            require(outputs.setdefault(label, dest) == dest, '两个方案未复用各臂的输出缓冲')
    spans = sorted(inputs + outputs['a'] + outputs['b'])
    require(all(x[1] <= y[0] for x, y in zip(spans, spans[1:])), '输入或双臂输出缓冲区重叠')


def advance(span, previous):
    require(type(span) is list and len(span) == 2 and all(type(x) is int for x in span)
            and previous < span[0] < span[1], '重置、执行或校验时序不符')
    return span[1]


def duration(events):
    # The earliest dispatch and start are independent batch boundaries.
    dispatch = min(ns for action, lane, _, ns in events if action == 'dispatch' and lane == 'image')
    start = min(ns for action, lane, _, ns in events if action == 'start' and lane == 'image')
    return start - dispatch


def measure_scheme(block, scheme, binary, tiles, previous):
    arms = block[scheme]
    first, second = block['order'].lower()
    elapsed = []
    for label in (first, second):
        arm = arms[label]
        previous = advance(arm['reset'], previous)
        # Both labels have the same four-image admission limit.
        metrics, previous = ahead_check.measure(arm, 'a', binary, block['expected'], tiles, previous)
        if metrics['errors']:
            raise Violation(scheme + ' 方案 ' + label + ' 臂' + '、'.join(metrics['errors']) + '异常')
        elapsed.append(duration(arm['events']))
        if scheme == 'C' or label == second:
            previous = advance(arm['check'], previous)
    if scheme == 'D':
        previous = advance(arms[first]['check'], previous)
    return elapsed[1] - elapsed[0], previous


def summarize(rows):
    orders = {}
    for order in ('AB', 'BA'):
        gains = [row['gain'] for row in rows if row['order'] == order]
        require(len(gains) == 25, '每种臂顺序须保留25个区块')
        orders[order] = dict(wins=sum(gain > 0 for gain in gains), median_ns=median(gains))
    return dict(orders=orders, rows=rows)


def collect(doc):
    loads, pins = doc['loads'], doc['pins']
    digests(pins, ('scheduler', 'entry', 'classifier', 'source', 'binary', 'table'))
    require(type(loads) is dict and set(loads) == set(LOADS) and
            all(type(items) is list and len(items) == 50 for items in loads.values()),
            '两类负载均须保留完整50个区块')
    rows = {load: [] for load in LOADS}
    previous = -1
    seen = set()
    for group in range(1, 6):
        for load, tiles in LOADS.items():
            for index in range(1, 11):
                offset = 10 * (group - 1) + index - 1
                block = loads[load][offset]
                order = 'AB' if index % 2 else 'BA'
                plan = 'CD' if offset % 4 in (0, 3) else 'DC'
                require(type(block['group']) is int and block['group'] == group and
                        type(block['index']) is int and block['index'] == index and
                        block['order'] == order and block['plan'] == plan,
                        '配对组序、臂顺序或方案顺序不符')
                digests(block['inputs'], IMAGES)
                digests(block['expected'], KEYS)
                for digest in block['inputs'].values():
                    require(digest not in seen, '独立合成输入重复')
                    seen.add(digest)
                verify_layout(block, load)
                differences = {}
                for scheme in plan:
                    differences[scheme], previous = measure_scheme(
                        block, scheme, pins['binary'], tiles, previous)
                c, d = differences['C'], differences['D']
                rows[load].append(dict(group=group, index=index, order=order, plan=plan,
                                       c=c, d=d, gain=abs(c) - abs(d)))
    return {load: summarize(items) for load, items in rows.items()}


def verify(doc):
    try:
        loads = collect(doc)
    except Violation as exc:
        return dict(verdict='refuted', reason=str(exc), loads={})
    except Missing as exc:
        return dict(verdict='undetermined', reason=str(exc), loads={})
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return dict(verdict='undetermined', reason='原始时序或区块证据缺失或异常', loads={})
    failures = []
    for order, summary in loads['7tiles']['orders'].items():
        if summary['wins'] < 20:
            failures.append(order + ' 绝对差缩小不足20个区块')
        if summary['median_ns'] <= 0:
            failures.append(order + ' 改善中位数非正')
    if failures:
        return dict(verdict='refuted', reason='七图块 ' + '，'.join(failures), loads=loads)
    return dict(verdict='supported', reason='七图块两种臂顺序均达到派发至开始区间绝对差缩小门槛',
                loads=loads)
