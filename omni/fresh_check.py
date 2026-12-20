"""Reconstruct two immediate-check A/A pairs with distinct prebuilt inputs."""
from omni import defer_check
from omni.local_search import LOADS as DIMENSIONS
from omni.natural_check import IMAGES, KEYS, LOADS, Missing, Violation, digests, require


def prepared(block, load, seen, previous):
    sizes = [3 * w * h for _ in IMAGES for w, h in DIMENSIONS[load]]
    output_sizes = [4 * size + 8 for size in sizes]
    inputs, outputs = {}, {}
    # Preparation order is fixed even when execution begins with Y.
    for name in ('X', 'Y'):
        pair = block[name]
        previous = defer_check.advance(pair['prepare'], previous)
        digests(pair['inputs'], IMAGES)
        digests(pair['expected'], KEYS)
        for digest in pair['inputs'].values():
            require(digest not in seen, '独立合成图片摘要重复')
            seen.add(digest)
        for label in ('a', 'b'):
            layout = pair[label]['layout']
            require(type(layout) is dict and set(layout) == {'input', 'output'}, '缓冲布局缺失')
            source = defer_check.intervals(layout, 'input', sizes)
            target = defer_check.intervals(layout, 'output', output_sizes)
            require(inputs.setdefault(name, source) == source, '同一对两臂未共享输入')
            require(outputs.setdefault(label, target) == target, '两对未复用同一臂输出缓冲')
    spans = sorted(inputs['X'] + inputs['Y'] + outputs['a'] + outputs['b'])
    require(all(x[1] <= y[0] for x, y in zip(spans, spans[1:])), '输入或输出缓冲重叠')
    require(type(block['ready']) is int and previous < block['ready'], '输入准备与就绪时序不符')
    return block['ready']


def measure(block, binary, tiles, previous):
    differences = []
    for name in block['plan']:
        pair = block[name]
        # C invokes the immediate-check path for both arms in either pair.
        immediate = {'C': {k: pair[k] for k in ('a', 'b')},
                     'expected': pair['expected'], 'order': block['order']}
        try:
            delta, previous = defer_check.measure_scheme(immediate, 'C', binary, tiles, previous)
        except Violation as exc:
            raise Violation(name + ' 对' + str(exc).removeprefix('C 方案')) from exc
        differences.append(delta)
    first, second = differences
    return dict(group=block['group'], index=block['index'], order=block['order'],
                plan=block['plan'], first=first, second=second,
                gain=abs(first) - abs(second)), previous


def collect(doc):
    pins, loads = doc['pins'], doc['loads']
    digests(pins, ('scheduler', 'entry', 'classifier', 'source', 'binary', 'table'))
    require(type(loads) is dict and set(loads) == set(LOADS) and
            all(type(items) is list and len(items) == 50 for items in loads.values()),
            '两类负载均须完整保留50个区块')
    rows = {load: [] for load in LOADS}
    previous = -1
    seen = set()
    for group in range(1, 6):
        for load, tiles in LOADS.items():
            for index in range(1, 11):
                offset = 10 * (group - 1) + index - 1
                block = loads[load][offset]
                order = 'AB' if index % 2 else 'BA'
                plan = 'XY' if offset % 4 in (0, 3) else 'YX'
                require(type(block['group']) is int and block['group'] == group and
                        type(block['index']) is int and block['index'] == index and
                        block['order'] == order and block['plan'] == plan,
                        '区块组序、臂顺序或图片执行顺序不符')
                previous = prepared(block, load, seen, previous)
                result, previous = measure(block, pins['binary'], tiles, previous)
                rows[load].append(result)
    return {load: defer_check.summarize(items) for load, items in rows.items()}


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
            failures.append(order + ' 第二对绝对差缩小不足20个区块')
        if summary['median_ns'] <= 0:
            failures.append(order + ' 绝对差缩小量中位数非正')
    if failures:
        return dict(verdict='refuted', reason='七图块 ' + '，'.join(failures), loads=loads)
    return dict(verdict='supported', reason='七图块两种臂顺序均达到新图第二对绝对差缩小门槛',
                loads=loads)
