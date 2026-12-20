"""Deterministic protocol checks. No hardware claims or performance rewards."""
import json
from pathlib import Path
from copy import deepcopy

from loop import check
from . import attempts, parity, rehearsal, schedule, series
from .pipeline import fingerprint, normalize, run, verify
from .rollout import plan

SCENES = {'new': ('image', 'image'), 'replay': ('image', 'image'),
          'mixed': ('long', 'image', 'short'), 'text': ('text', 'text')}


ORDERS = ('AB', 'BA', 'AB', 'BA')


def _suffix(holdout, window):
    if window is not None:
        check(holdout and type(window) is int and window >= 1, 'invalid synthetic window')
    if not holdout:
        return ''
    return '-held' if window in (None, 1) else '-held-' + str(window)


def requests(window=None):
    """Prepare synthetic inputs without generating any response events."""
    suffix = _suffix(True, window)
    scenes = {}
    for scene, roles in SCENES.items():
        waves = []
        for n, order in enumerate(ORDERS):
            rows = []
            for j, role in enumerate(roles):
                key = fingerprint([role, f'-{scene}-{n}-{j}{suffix}'])
                row = dict(role=role, input=key)
                if role == 'image':
                    row['image_sha256'] = fingerprint(['image', key])
                rows.append(row)
            waves.append(dict(order=order, requests=rows))
        scenes[scene] = dict(workload=fingerprint([scene, roles]), waves=waves)
    return dict(schema='ops-requests-v1', scenarios=scenes)


def stream(identity, role, arrival, delay, answer='ok', completion=False):
    start = arrival * 1_000_000
    first = start + delay * 1_000_000

    def event(t, **obj):
        return [t, 'data: '+json.dumps(obj, separators=(',', ':'))]

    usage = dict(prompt_tokens=16, completion_tokens=2, total_tokens=18,
                 prompt_tokens_details=dict(cached_tokens=0))
    if completion:
        events = [event(first, choices=[dict(index=0, text=answer, finish_reason=None)]),
                  event(first+9_000_000, choices=[dict(index=0, text='', finish_reason='stop')],
                        usage=usage)]
    else:
        events = [
            event(start+1, choices=[dict(index=0, delta={'role':'assistant'}, finish_reason=None)]),
            event(first, choices=[dict(index=0, delta={'content':answer}, finish_reason=None)]),
            event(first+8_000_000, choices=[dict(index=0, delta={}, finish_reason='stop')]),
            event(first+9_000_000, choices=[], usage=usage),
        ]
    events.append([first+10_000_000, 'data: [DONE]'])
    return dict(id=identity, role=role, input=fingerprint([role, identity[1:]]),
                start_ns=start, events=events)


def simulated_image_trace(doc):
    """For synthetic fixtures only. Engine cache events are required in real captures."""
    service = doc['service']
    return [dict(id=row['id'], revision=service[side], input=row['input'],
                 image_sha256=fingerprint(['image', row['input'].lower()]),
                 lookups=2, hits=2 if service['scenario'] == 'replay' else 0)
            for pair in doc['pairs'] for side in ('baseline', 'candidate')
            for row in pair[side] if row['role'] == 'image']


def fixture(engine='vllm', holdout=False, *, short_gap_ns=None, window=None):
    """Optionally split short text into two pieces without changing total latency."""
    suffix = _suffix(holdout, window)
    if short_gap_ns is not None:
        check(type(short_gap_ns) is int and 0 <= short_gap_ns <= 8_000_000, 'invalid synthetic gap')
    docs = []
    for scene, roles in SCENES.items():
        service = dict(engine=engine, model='fixture', baseline='original', candidate='proposal',
                       environment='synthetic-v1', workload=fingerprint([scene, roles]),
                       scenario=scene, concurrency=len(roles), platform='kp',
                       device='910B2', devices=1, cores=8)
        pairs = []
        for n, order in enumerate(ORDERS):
            pair = dict(round=n, order=order)
            for i, label in enumerate(order):
                start = (n*2+i)*1000
                side = 'baseline' if label == 'A' else 'candidate'
                pair[side] = [stream(f'{label}-{scene}-{n}-{j}{suffix}', role, start+2*j,
                                     100 if label == 'A' else 85, completion=engine == 'sglang')
                              for j, role in enumerate(roles)]
                if short_gap_ns is not None and 'short' in roles:
                    gap = short_gap_ns if n == 1 and side == 'candidate' else 4_000_000
                    events = pair[side][roles.index('short')]['events']
                    index = 0 if engine == 'sglang' else 1
                    first, line = events[index]
                    events[index:index+1] = [[first, line.replace('"ok"', '"o"')],
                                             [first + gap, line.replace('"ok"', '"k"')]]
            pairs.append(pair)
        docs.append(dict(schema='ops-sse-v1', service=service, pairs=pairs, nodes=[
            dict(node='node-a', platform='kp', device='910B2', free_cores=16, free_devices=1)]))
        if scene != 'text':
            docs[-1]['image_cache'] = simulated_image_trace(docs[-1])
    return dict(schema='ops-suite-v1', source='synthetic',
                required_scenarios=list(SCENES), documents=docs)


def with_numa(bundle, device_domain=0, cores=(8, 8)):
    """Synthetic one-card inventory. Domain IDs are local to each node."""
    data = deepcopy(bundle)
    for doc in data['documents']:
        node = doc['nodes'][0]
        node['numa_domains'] = [dict(id=i, free_cores=n, free_devices=int(i == device_domain))
                                for i, n in enumerate(cores)]
    return data


def with_devices(bundle, first='a', second='b'):
    """Two synthetic cards, one per NUMA domain. No host discovery."""
    result = with_numa(bundle)
    for doc in result['documents']:
        node = doc['nodes'][0]
        node['free_devices'] = 2
        for domain, token in zip(node['numa_domains'], (first, second)):
            domain.update(free_devices=1, free_device_ids=[fingerprint(['fixture-card', token])])
    return result


def with_memory(bundle, amounts=(61440, 20480), cards=1):
    """Two synthetic devices on one node. All memory figures are MiB."""
    result = with_devices(bundle)
    for doc in result['documents']:
        doc['service']['devices'] = cards
        node = doc['nodes'][0]
        ids = [d['free_device_ids'][0] for d in node.pop('numa_domains')]
        node.update(free_device_ids=ids, free_device_memory_mib=dict(zip(ids, amounts)))
    return result


def with_cluster(bundle, qualified=(2, 1, 2)):
    """Two single-card NUMA domains per synthetic node, with variable free memory."""
    result = deepcopy(bundle)
    for doc in result['documents']:
        nodes = []
        for index, count in enumerate(qualified):
            domains = []
            for domain in range(2):
                key = fingerprint(['fixture-cluster', index, domain])
                domains.append(dict(id=domain, free_cores=8, free_devices=1,
                                    free_device_ids=[key],
                                    free_device_memory_mib={key: 40960 if domain < count else 20480}))
            nodes.append(dict(node=f'node-{index}', platform='kp', device='910B2',
                              free_cores=16, free_devices=2, numa_domains=domains))
        doc['nodes'] = nodes
    return result


def smoke():
    policy = json.loads(Path(__file__).with_name('example_slo.json').read_text())
    bundle = fixture()
    receipt = run(bundle, policy)
    check(receipt['review']['state'] == 'manual_review', 'positive control blocked')
    verify(bundle, policy, json.loads(json.dumps(receipt)))
    other = fixture('sglang')
    completion = run(other, policy)
    aligned = parity.compare(bundle, receipt, other, completion, policy)
    check(aligned['state'] == 'matched' and
          sum(s['compared_requests'] for s in aligned['scenarios'].values()) == 72 and
          completion['review']['scenarios'] == receipt['review']['scenarios'],
          'chat and completion results differ')
    checks = {'complete': 'manual_review', 'completion_parity': aligned['state']}

    def parity_hold(name, case, reason):
        independent = run(case, policy)
        check(independent['review']['state'] == 'manual_review' and
              independent['review']['scenarios'] == receipt['review']['scenarios'],
              'expected identical per-engine summaries')
        report = parity.compare(bundle, receipt, case, independent, policy)
        check(report['state'] == 'hold' and report['reasons'] == [reason], 'missed '+name)
        checks[name] = report['state']
        return report

    altered = deepcopy(other)
    reordered = deepcopy(other)
    for arm in ('baseline', 'candidate'):
        event = altered['documents'][0]['pairs'][0][arm][0]['events'][0]
        event[1] = event[1].replace('"ok"', '"different"')
        x, y = reordered['documents'][3]['pairs'][0][arm]
        x['input'], y['input'] = y['input'], x['input']
    divergent = parity_hold('engine_output_drift', altered, 'new:output')
    permuted = parity_hold('engine_request_order', reordered, 'text:input')
    changed_image = deepcopy(other)
    for record in changed_image['documents'][0]['image_cache']:
        if record['input'] == other['documents'][0]['image_cache'][0]['input']:
            record['image_sha256'] = fingerprint('different-image')
    image_drift = parity_hold('engine_image_drift', changed_image, 'new:image')

    initial_pair = [bundle, other]
    later_pair = [fixture(holdout=True), fixture('sglang', holdout=True)]
    joint = rehearsal.rehearse(initial_pair, later_pair, aligned, policy)
    check(joint['state'] == 'manual_review' and not joint['reasons'], 'joint rehearsal blocked')
    changed_pair = deepcopy(later_pair)
    for arm in ('baseline', 'candidate'):
        event = changed_pair[1]['documents'][2]['pairs'][1][arm][2]['events'][0]
        event[1] = event[1].replace('"ok"', '"different"')
    changed_output = rehearsal.rehearse(initial_pair, changed_pair, aligned, policy)
    check(changed_output['state'] == 'hold' and changed_output['reasons'] == ['holdout:mixed:output']
          and all(p['state'] == 'manual_review' for p in changed_output['engines'].values()),
          'independent plans masked inconsistent holdout output')
    # Each pair differs by at most 60 ns. Opposite corners differ by 120 ns.
    early, late = deepcopy(initial_pair), deepcopy(later_pair)
    for source, delta in ((early[0], -60), (late[1], 60)):
        for arm in ('baseline', 'candidate'):
            row = source['documents'][2]['pairs'][1][arm][2]
            row['start_ns'] += delta
            for event in row['events']:
                event[0] += delta
    tolerance = dict(policy, arrival_tolerance_ns=100)
    timed = parity.compare(early[0], run(early[0], tolerance), early[1], run(early[1], tolerance), tolerance)
    spread = rehearsal.rehearse(early, late, timed, tolerance)
    check(spread['state'] == 'hold' and spread['reasons'] == ['joint_arrival_mismatch:mixed']
          and spread['arrival']['mixed']['max_spread_ns'] == 120, 'joint tolerance bypass')
    checks.update(joint_rehearsal=joint['state'], joint_output_drift=changed_output['state'],
                  joint_arrival_spread=spread['state'])

    fresh = [fixture(e, True, window=2) for e in ('vllm', 'sglang')]
    audit = series.assess(initial_pair, [later_pair, fresh], aligned, policy)
    check(audit['state'] == 'manual_review' and audit['disjoint_reviews'] == 2, 'fresh windows blocked')
    reused = deepcopy(fresh)
    for source, repeat in zip(later_pair, reused):
        for arm in ('baseline', 'candidate'):
            row = source['documents'][2]['pairs'][0][arm][2]
            repeat['documents'][3]['pairs'][0][arm][0]['input'] = row['input'].upper()
    collision = series.assess(initial_pair, [later_pair, reused], aligned, policy)
    check(collision['state'] == 'hold' and collision['manual_reviews'] == 2
          and collision['disjoint_reviews'] == 0 and collision['reasons'] == ['reused_inputs'],
          'cross-scene sample reuse overlooked')
    images = deepcopy(fresh)
    for source, repeat in zip(later_pair, images):
        for record in repeat['documents'][1]['image_cache']:
            if record['input'] == repeat['documents'][1]['image_cache'][0]['input']:
                record['image_sha256'] = source['documents'][0]['image_cache'][0]['image_sha256']
    repeated_image = series.assess(initial_pair, [later_pair, images], aligned, policy)
    check(repeated_image['state'] == 'hold' and repeated_image['manual_reviews'] == 2
          and repeated_image['reasons'] == ['reused_images'], 'cross-window image reuse overlooked')
    checks.update(series_independent=audit['state'], series_input_reuse=collision['state'],
                  series_image_reuse=repeated_image['state'])

    scheduled = schedule.register(policy, (requests(i) for i in (1, 2, 3)))
    anchor = parity.compare(bundle, run(bundle, scheduled), other, run(other, scheduled), scheduled)
    third = [fixture(e, True, window=3) for e in ('vllm', 'sglang')]
    full = series.assess(initial_pair, [later_pair, fresh, third], anchor, scheduled)
    omitted = series.assess(initial_pair, [later_pair, third], anchor, scheduled)
    swapped_slots = deepcopy(fresh)
    for engine in swapped_slots:
        for arm in ('baseline', 'candidate'):
            x, y = engine['documents'][3]['pairs'][0][arm]
            x['input'], y['input'] = y['input'], x['input']
    drifted = series.assess(initial_pair, [later_pair, swapped_slots, third], anchor, scheduled)
    check(full['state'] == 'manual_review' and not full['schedule']['missing'], 'scheduled suite blocked')
    for result in (omitted, drifted):
        check(result['state'] == 'hold' and result['reasons'] == ['schedule_mismatch']
              and result['schedule']['missing'] == [2] and result['schedule']['mismatched'] == [2],
              'unreported or changed holdout accepted')
    checks.update(schedule_complete=full['state'], schedule_omission=omitted['state'],
                  schedule_slot_change=drifted['state'])

    streaming = dict(policy, stream_limits_ns=dict(short=dict(max_gap=5_000_000, done_tail=8_000_000)))
    smooth = fixture(short_gap_ns=4_000_000)
    smooth_review = run(smooth, streaming)
    check(smooth_review['review']['state'] == 'manual_review', 'stream timing positive control')
    stalled = plan(smooth, smooth_review, streaming, fixture(holdout=True, short_gap_ns=7_000_000))
    check(stalled['state'] == 'rollback_review' and 'mixed:warning:stream_slo:short:max_gap' in stalled['reasons'],
          'content pause not detected')
    tracked = schedule.register(streaming, [requests(1), requests(2)], track_attempts=True)
    reference = [smooth, fixture('sglang', short_gap_ns=4_000_000)]
    anchor = parity.compare(smooth, run(smooth, tracked), reference[1], run(reference[1], tracked), tracked)

    def attempt_series(gap):
        log = None
        windows = []
        for index, pause in ((1, gap), (2, 4), (1, 4)):
            log = attempts.record(anchor, tracked, log, begin=index)
            batch = [fixture(e, True, window=index, short_gap_ns=pause*1_000_000)
                     for e in ('vllm', 'sglang')]
            windows.append(batch)
            log = attempts.record(anchor, tracked, log, pair=batch)
        return series.assess(reference, windows, anchor, tracked, journal=log,
                             checkpoint=log['checkpoint_sha256'])

    retried = attempt_series(5)
    retained = attempt_series(7)
    check(retried['state'] == 'manual_review' and retried['disjoint_reviews'] == 2
          and retried['attempts']['retries'] == 1, 'retry counted as a new sample')
    check(retained['state'] == 'hold' and retained['windows'][0]['reasons'] == ['attempt_blocked']
          and retained['windows'][0]['attempts'][0]['engines']['left']['state'] == 'rollback_review',
          'retry masked failure')
    checks.update(healthy_retry=retried['state'], retry_after_failure=retained['state'])

    def one_side(window):
        left = fixture('vllm', True, window=window, short_gap_ns=7_000_000)
        started = attempts.record(anchor, tracked, begin=1)
        saved = attempts.record(anchor, tracked, started, failed='timeout', completed=('left', left))
        result = series.assess(reference, [], anchor, tracked, journal=saved,
                               checkpoint=saved['checkpoint_sha256'], partials=[(1, left)])
        check(result['disjoint_reviews'] is None and result['state'] == 'hold', 'partial given credit')
        return result

    incomplete, off_plan = one_side(1), one_side(2)
    alert = incomplete['windows'][0]['attempts'][0]
    ignored = off_plan['windows'][0]['attempts'][0]
    check(alert['missing'] == 'right' and alert['engines']['left']['state'] == 'rollback_review'
          and alert['engines']['left']['holdout_stream']['mixed']['short']['candidate']['max_gap']['over_limit'] == 1,
          'local alarm lost during peer timeout')
    check(not ignored['engines'] and ignored['reasons'] == ['partial_schedule_mismatch'],
          'off-plan capture attributed to service')
    checks.update(partial_alarm=incomplete['state'], partial_wrong_window=off_plan['state'])

    tail = run(fixture('sglang', short_gap_ns=1_000_000), streaming)['review']
    check(tail['state'] == 'hold' and 'mixed:warning:stream_slo:short:done_tail' in tail['reasons'],
          'long completion tail not detected')
    unknown = plan(smooth, smooth_review, streaming, fixture(holdout=True))
    check(unknown['state'] == 'hold' and unknown['suggestion']['topic'] == 'stream_evidence'
          and unknown['rollback'] is None, 'single chunk reported as a measured gap')
    checks.update(stream_limits=smooth_review['review']['state'], stream_pause=stalled['state'],
                  stream_tail=tail['state'], stream_gap_unobserved=unknown['state'])

    def must_hold(name, case):
        report = run(case, policy)['review']
        check(report['state'] == 'hold' and report['reasons'], 'unsafe control '+name)
        checks[name] = 'hold'

    regression = deepcopy(bundle)
    mixed = regression['documents'][2]['pairs'][0]['candidate']
    for ev in mixed[2]['events'][1:]:
        ev[0] += 170_000_000
    must_hold('mixed_short_regression', regression)
    mismatch = deepcopy(bundle)
    events = mismatch['documents'][0]['pairs'][1]['candidate'][0]['events']
    events[1][1] = events[1][1].replace('"ok"', '"different"')
    must_hold('output_mismatch', mismatch)
    unavailable = deepcopy(bundle)
    for d in unavailable['documents']:
        d['nodes'][0]['free_devices'] = 0
    must_hold('no_capacity', unavailable)
    must_hold('numa_fragmented', with_numa(bundle, device_domain=1, cores=(12, 4)))
    strict = dict(policy, require_numa=True)
    local = with_numa(bundle)
    frozen = run(local, strict)
    check(frozen['review']['state'] == 'manual_review', 'valid NUMA placement blocked')
    moved = plan(local, frozen, strict, with_numa(fixture(holdout=True), device_domain=1))
    check(moved['state'] == 'hold' and moved['reasons'] == ['no_common_numa']
          and moved['suggestion']['topic'] == 'capacity', 'NUMA drift accepted')
    checks.update(numa_colocated=frozen['review']['state'], holdout_numa_changed=moved['state'])
    identified = dict(strict, require_device_ids=True)
    devices = with_devices(bundle)
    registered = run(devices, identified)
    check(registered['review']['state'] == 'manual_review' and
          registered['review']['eligible_nodes'][0]['resource_upper_bound'] == 2,
          'identified device bound')
    duplicate = run(with_devices(bundle, 'a', 'a'), identified)['review']
    check(duplicate['state'] == 'hold' and 'invalid_inventory:new' in duplicate['reasons'],
          'duplicate device ownership accepted')
    later = fixture(holdout=True)
    partial_pool = plan(devices, registered, identified, with_devices(later, 'a', 'c'))
    check(partial_pool['state'] == 'manual_review' and
          partial_pool['eligible_nodes'][0]['resource_upper_bound'] == 1,
          'partial card intersection overcounted')
    replaced = plan(devices, registered, identified, with_devices(later, 'c', 'd'))
    check(replaced['state'] == 'hold' and replaced['reasons'] == ['no_common_devices']
          and replaced['suggestion']['topic'] == 'capacity', 'replacement devices accepted')
    checks.update(duplicate_device=duplicate['state'], partial_device_pool=partial_pool['state'],
                  holdout_device_replacement=replaced['state'])
    memory_policy = dict(policy, min_device_memory_mib=40960)
    measured = with_memory(bundle)
    qualified = run(measured, memory_policy)
    check(qualified['review']['state'] == 'manual_review' and
          qualified['review']['eligible_nodes'][0]['resource_upper_bound'] == 1,
          'single-device memory bound')
    pooled = run(with_memory(bundle, cards=2), memory_policy)['review']
    check(pooled['state'] == 'hold' and 'insufficient_device_memory:new' in pooled['reasons'],
          'pooled memory masked an undersized device')
    swapped = plan(measured, qualified, memory_policy, with_memory(later, (20480, 61440)))
    check(swapped['state'] == 'hold' and swapped['reasons'] == ['no_common_devices']
          and swapped['suggestion']['topic'] == 'capacity', 'eligible memory moved between devices')
    checks.update(memory_qualified=qualified['review']['state'], memory_pooled=pooled['state'],
                  holdout_memory_swapped=swapped['state'])
    cluster_policy = dict(identified, min_device_memory_mib=40960,
                          target_replicas=3, tolerated_node_failures=1)
    cluster = with_cluster(bundle)
    initial = run(cluster, cluster_policy)
    stable = plan(cluster, initial, cluster_policy, with_cluster(later))
    check(stable['state'] == 'manual_review' and stable['replica_capacity']['surviving_upper_bound'] == 3,
          'lost a complete replica on a valid cluster')
    too_small = run(cluster, dict(cluster_policy, target_replicas=6))['review']
    check(too_small['state'] == 'hold' and too_small['reasons'] == ['insufficient_replicas'],
          'replica target above total capacity accepted')
    changed = plan(cluster, initial, cluster_policy, with_cluster(later, (1, 2, 2)))
    check(changed['state'] == 'hold' and changed['reasons'] == ['insufficient_failover']
          and changed['replica_capacity']['scope'] == 'joint'
          and changed['replica_capacity']['surviving_upper_bound'] == 2,
          'node loss after device intersection ignored')
    checks.update(node_loss_tolerated=stable['state'], replica_shortfall=too_small['state'],
                  holdout_failover_shortfall=changed['state'])
    missing = deepcopy(bundle)
    missing['documents'].pop(2)
    must_hold('missing_mixed', missing)
    bad = deepcopy(bundle)
    bad['documents'][0]['pairs'][0]['baseline'][0]['events'].pop()
    try:
        run(bad, policy)
    except ValueError:
        checks['truncated_stream'] = 'rejected'
    else:
        raise ValueError('truncated stream accepted')
    broken = deepcopy(bundle)
    broken['documents'][2] = normalize(broken['documents'][2])
    broken['documents'][2]['pairs'][0]['candidate'][2].update(failed=True, error='timeout')
    must_hold('failed_wave', broken)
    counts = deepcopy(bundle)
    events = counts['documents'][3]['pairs'][0]['candidate'][0]['events']
    events[-2][1] = events[-2][1].replace('"completion_tokens":2', '"completion_tokens":4')
    try:
        run(counts, policy)
    except ValueError:
        checks['token_total_mismatch'] = 'rejected'
    else:
        raise ValueError('contradictory usage accepted')
    held = fixture(holdout=True)
    skew = deepcopy(held)
    for arm in ('candidate', 'baseline'):
        row = skew['documents'][2]['pairs'][1][arm][-1]
        row['start_ns'] += 1_000_000
        for event in row['events']:
            event[0] += 1_000_000
        if arm == 'candidate':
            must_hold('arrival_skew', skew)
    shifted = plan(bundle, receipt, policy, skew)
    check(shifted['state'] == 'hold' and shifted['reasons'] == ['arrival_mismatch:mixed']
          and shifted['suggestion']['topic'] == 'arrival_schedule', 'changed holdout schedule')
    checks['holdout_arrival_skew'] = shifted['state']
    absent = deepcopy(held)
    absent['documents'][1].pop('image_cache')
    must_hold('replay_without_image_evidence', absent)
    partial = deepcopy(held)
    partial['documents'][1]['image_cache'][0]['hits'] = 1
    must_hold('replay_partial_hit', partial)
    warm = deepcopy(held)
    for pair in warm['documents'][1]['pairs']:
        for arm in ('baseline','candidate'):
            for row in pair[arm]:
                line = row['events'][-2]
                line[1] = line[1].replace('"cached_tokens":0', '"cached_tokens":4')
    drift = plan(bundle, receipt, policy, warm)
    check(drift['state'] == 'hold' and drift['reasons'] == ['cache_profile_changed:replay']
          and drift['suggestion']['topic'] == 'cache', 'unmatched KV profile')
    checks['holdout_cache_drift'] = drift['state']
    collapsed = deepcopy(held)
    for pair in collapsed['documents'][0]['pairs']:
        for arm in ('baseline','candidate'):
            for row in pair[arm]:
                row['input'] = 'f'*64
    repeated = plan(bundle, receipt, policy, collapsed)
    check('wave_profile_changed' in repeated['reasons'] and repeated['state'] == 'hold',
          'holdout diversity loss')
    checks['holdout_diversity_loss'] = repeated['state']
    replay = plan(bundle, receipt, policy, bundle)
    check(replay['state'] == 'hold' and 'reused_input' in replay['reasons'], 'sample reuse')
    success = plan(bundle, receipt, policy, held)
    check(success['state'] == 'manual_review', 'valid shadow window blocked')
    short = held['documents'][2]['pairs'][0]['candidate'][2]
    for ev in short['events'][1:]:
        ev[0] += 170_000_000
    alarm = plan(bundle, receipt, policy, held)
    check(alarm['state'] == 'rollback_review' and alarm['rollback'] == 'original'
          and alarm['suggestion']['topic'] == 'slo', 'missing rollback or wrong attribution')
    checks.update(holdout_reuse=replay['state'], independent_window=success['state'],
                  shadow_regression=alarm['state'])
    return dict(schema='ops-smoke-v1', source='synthetic', checks=checks,
                rehearsal_sha256=fingerprint([replay, success, alarm, shifted, drift, frozen, moved,
                                               registered, partial_pool, replaced, qualified, swapped,
                                               stable, too_small, changed, aligned, divergent,
                                               permuted, image_drift, joint, changed_output, spread,
                                               smooth_review, stalled, tail, unknown,
                                               audit, collision, repeated_image, full, omitted, drifted,
                                               retried, retained, incomplete, off_plan]),
                receipt_sha256=fingerprint(receipt), completion_sha256=fingerprint(completion),
                auto_promote=False)
