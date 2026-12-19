"""Recover service-level samples from existing 1216 and verified online archives."""
import json
import math
from collections import defaultdict

import feedback
import loop
from loop import check
from omni.score import digest
from .service import compare

MAIN = 'new/1152×768'
MIX = 'mixed/1152×768'
HOT = 'replay/1152×768'


def request(row, role):
    chunks = row['items']
    stamps = [row['start'], *(t for t, _ in chunks), row['end']]
    check(chunks and chunks[0][1] and stamps == sorted(stamps), 'bad streaming record')
    return dict(id=row['rid'], role=role, input=row['sha'],
                output=digest(''.join(x for _, x in chunks)), finish=row['finish'],
                tokens=row['usage']['completion_tokens'], start_ns=row['start'],
                first_ns=chunks[0][0], end_ns=row['end'])


def normalize(rows, mixed):
    roles = (['long', 'short'] if mixed else []) + ['image']*4
    check(len(rows) == len(roles), 'expected four images per wave')
    return [request(r, role) for r, role in zip(rows, roles)]


def historical(root, policy):
    folder = root/'archive/1216-omni'
    feedback.verify(folder)
    hashes = feedback.load(folder/'source.json')
    src = root.parent/'tests/omni_gil/size16'
    reference = feedback.load(folder/'combo.json')
    extra = feedback.load(folder/'combo_extra.json')
    groups = defaultdict(lambda: defaultdict(list))
    for key in ['N/measure.raw', 'A/measure.raw', 'E/measure.raw', 'E/hot.raw', 'E/mixed.raw']:
        path = src/key
        check(loop.digest(path) == hashes[key], 'Omni archive input drift '+key)
        for line in path.read_text().splitlines():
            w = json.loads(line)
            if w['n'] < 0 or w['tag'] == 'T' or w.get('kind') == 'prime':
                continue
            if key.endswith('measure.raw'):
                check(w['tag'] == key[0], 'wrong baseline or variant')
                scene = 'new/' + '×'.join(map(str, w['sz']))
            elif key == 'E/hot.raw':
                check(w['kind'] == 'hit' and w['sz'] == [1152,768], 'wrong replay')
                scene = HOT
            else:
                scene = MIX
            waves = groups[scene][w['tag']]
            check(w['n'] == len(waves), 'missing, repeated or unordered round')
            waves.append(normalize(w['rows'], scene == MIX))
    check(len(reference) == 15 and set(groups) == {'new/'+k for k in reference} | {MIX, HOT},
          'scenario coverage drift')
    results = {}
    for scene, group in sorted(groups.items()):
        check(set(group) == set('NAE') and all(len(v) == 8 for v in group.values()),
              'incomplete 1216 data')
        results[scene] = {}
        for mode in 'AE':
            result = compare(group['N'], group[mode], policy, 1)
            for variant, data in [('N', result['baseline']), (mode, result['candidate'])]:
                if scene == MIX:
                    ref = extra['mixed'][variant]
                    keys = [('short', 'ttft'), ('long', 'tpot')]
                else:
                    ref = (extra['hot'] if scene == HOT else reference[scene.split('/')[1]])[variant]
                    keys = [('image', m) for m in ('ttft', 'tpot', 'e2e')]
                for role, name in keys:
                    actual = data['roles'][role]['mean_ms'][name]
                    check(math.isclose(ref[name], actual, abs_tol=1e-6), 'archived mean drift')
            if scene.startswith('new/'):
                result['warnings'].append('independent_starts')
                if result['state'] in ('inspect', 'retest'):
                    result['state'] = 'descriptive'
            results[scene][mode] = result
    return results


def verified_online(folder, policy):
    """The online scorer remains authoritative for route, order, cache and outputs."""
    feedback.verify(folder)
    record = feedback.load(folder/'record.json')
    score = feedback.verified_service(folder, record)
    if score is None:
        return dict(status='invalid')
    by_mode = defaultdict(list)
    for line in (folder/'mixed.raw').read_text().splitlines():
        w = json.loads(line)
        if w['n'] >= 0:
            by_mode[w['mode']].append(normalize(w['rows'], True))
    return dict(status=score['status'], target=record['target'],
                batch_vs_device=compare(by_mode['device_lut'], by_mode['batch_lut'], policy, 1),
                cpu_vs_original=compare(by_mode['N'], by_mode['A'], policy, 1))
