"""Commit to ordered request manifests before collecting holdout responses."""

from loop import check
from . import contract, pipeline
from .decision import INVALID, SCENARIOS
from .service import valid_digest, validate_policy


def _digest(value):
    check(valid_digest(value), 'invalid sample identity')
    return value.lower()


def _slot(role, key, image, members):
    request = dict(role=role, input=_digest(key))
    members['inputs'].add(request['input'])
    if role == 'image':
        request['image_sha256'] = _digest(image)
        members['images'].add(request['image_sha256'])
    return request


def _manifest(plan):
    """Validate input-only plans and canonicalize the digest case."""
    check(isinstance(plan, dict) and set(plan) == {'schema', 'scenarios'}
          and plan['schema'] == 'ops-requests-v1', 'expected input-only request plan')
    scenes = plan['scenarios']
    check(isinstance(scenes, dict) and scenes and set(scenes) <= set(SCENARIOS), 'invalid scenarios')
    members = dict(inputs=set(), images=set())
    canonical = {}
    for name, scene in scenes.items():
        check(isinstance(scene, dict) and set(scene) == {'workload', 'waves'}
              and isinstance(scene['workload'], str) and scene['workload'].strip(), 'invalid workload')
        waves = scene['waves']
        check(isinstance(waves, list) and waves, 'missing planned waves')
        canonical[name] = dict(workload=scene['workload'], waves=[])
        roles = None
        new_images = set()
        for wave in waves:
            check(isinstance(wave, dict) and set(wave) == {'order', 'requests'}
                  and wave['order'] in ('AB', 'BA'), 'invalid planned wave')
            rows = wave['requests']
            check(isinstance(rows, list) and rows, 'empty planned wave')
            slots = []
            for row in rows:
                check(isinstance(row, dict) and isinstance(row.get('role'), str)
                      and 'input' in row, 'invalid planned request')
                slot = _slot(row['role'], row['input'], row.get('image_sha256'), members)
                check(row.keys() == slot.keys(), 'unexpected request field')
                slots.append(slot)
            profile = [r['role'] for r in slots]
            contract.validate_roles(name, set(profile))
            if name == 'new':
                for slot in slots:
                    image = slot['image_sha256']
                    check(image not in new_images, 'repeated image in new scenario')
                    new_images.add(image)
            check(roles is None or roles == profile, 'planned roles changed')
            roles = profile
            canonical[name]['waves'].append(dict(order=wave['order'], requests=slots))
        check(sum(w['order'] == 'AB' for w in waves) * 2 == len(waves), 'unbalanced planned order')
    return pipeline.fingerprint(dict(schema='ops-requests-v1', scenarios=canonical)), members


def register(policy, plans, *, track_attempts=False):
    """Return a new policy with only per-window commitments. Never rewrite a schedule."""
    check('holdout_schedule' not in policy, 'schedule already registered')
    used = dict(inputs=set(), images=set())
    hashes = []
    for plan in plans:
        digest, members = _manifest(plan)
        for kind, keys in members.items():
            check(used[kind].isdisjoint(keys), 'planned windows reuse ' + kind)
            used[kind].update(keys)
        hashes.append(digest)
    registered = dict(policy, holdout_schedule=hashes)
    check(type(track_attempts) is bool, 'invalid tracking option')
    if track_attempts:
        registered['track_attempts'] = True
    validate_policy(registered)
    return registered


def _observed_request(row, images, members):
    image = None
    if row['role'] == 'image':
        record = images.pop(row['id'])
        check(_digest(record['input']) == _digest(row['input']), 'image binding changed')
        image = record['image_sha256']
    return _slot(row['role'], row['input'], image, members)


def _engine(bundle, members, scheduled):
    """Project each arm independently. Broken metadata need not erase known membership."""
    check(bundle['documents'], 'empty suite')
    views = {'baseline': {}, 'candidate': {}}
    complete = scheduled
    for doc in bundle['documents']:
        records = doc.get('image_cache', [])
        images = {r['id']: r for r in records}
        check(len(records) == len(images) and doc['pairs'], 'ambiguous window')
        service = doc.get('service')
        name = service.get('scenario') if isinstance(service, dict) else None
        complete = (complete and name in SCENARIOS and name not in views['baseline']
                    and isinstance(service.get('workload'), str))
        for arm, scenes in views.items():
            waves = []
            for index, wave in enumerate(doc['pairs']):
                check(wave[arm], 'empty wave')
                slots = [_observed_request(row, images, members) for row in wave[arm]]
                complete = (complete and type(wave.get('round')) is int and wave['round'] == index
                            and wave.get('order') in ('AB', 'BA'))
                if complete:
                    waves.append(dict(order=wave['order'], requests=slots))
            if complete:
                scenes[name] = dict(workload=service['workload'], waves=waves)
        check(not images, 'unbound images')
    if not complete:
        return {None}
    return {pipeline.fingerprint(dict(schema='ops-requests-v1', scenarios=scenes))
            for scenes in views.values()}


def observe_single(bundle):
    """Match both version arms from one engine without inventing the other."""
    members = dict(inputs=set(), images=set())
    try:
        digests = _engine(bundle, members, scheduled=True)
    except INVALID:
        return None, None
    return members, digests.pop() if len(digests) == 1 else None


def observe(pair, *, scheduled=False):
    """Keep sample membership even for failed streams or disagreeing arms."""
    members = dict(inputs=set(), images=set())
    digests = set()
    try:
        check(isinstance(pair, (tuple, list)) and len(pair) == 2, 'invalid window')
        for bundle in pair:
            digests.update(_engine(bundle, members, scheduled))
    except INVALID:
        return None, None
    return members, digests.pop() if len(digests) == 1 else None


def reconcile(expected, entries):
    """Positions are one-based. A shifted window still identifies its planned slot."""
    positions = {digest: index for index, digest in enumerate(expected, 1)}
    seen = set()
    for entry in entries:
        slot = positions.get(entry['requests_sha256'])
        entry['planned_index'] = slot
        if slot is not None:
            seen.add(slot)
    missing = sorted(set(positions.values()) - seen)
    mismatch = [e['index'] for e in entries if e['planned_index'] != e['index']]
    return dict(planned=len(expected), missing=missing, mismatched=mismatch)
