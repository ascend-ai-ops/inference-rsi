"""Check per-request prefix counters separately from image-cache lookups."""
from hashlib import sha256
import json
import re

from loop import check

FIELDS = ('id', 'revision', 'input', 'image_sha256', 'lookups', 'hits')


def image_records(records):
    """Project the engine trace onto safe fields before any SSE conversion."""
    check(isinstance(records, list), 'invalid image cache trace')
    cleaned = []
    for r in records:
        check(isinstance(r, dict) and all(k in r for k in FIELDS), 'incomplete cache trace')
        for key in ('id', 'revision'):
            check(isinstance(r[key], str) and r[key].strip(), 'invalid cache trace identity')
        for key in ('input', 'image_sha256'):
            check(isinstance(r[key], str) and re.fullmatch('[0-9a-fA-F]{64}', r[key]),
                  'invalid cache trace digest')
        check(type(r['lookups']) is int and type(r['hits']) is int and
              r['lookups'] > 0 and 0 <= r['hits'] <= r['lookups'], 'invalid cache counters')
        cleaned.append({k: r[k] for k in FIELDS})
    return cleaned


def prefix(row):
    if 'prefix_cache' not in row:
        return None
    value = row['prefix_cache']
    check(isinstance(value, dict), 'invalid prefix counters')
    prompt, cached = value.get('prompt_tokens'), value.get('cached_tokens')
    check(type(prompt) is int and type(cached) is int and 0 <= cached <= prompt,
          'invalid prefix counters')
    return prompt, cached


def review(doc):
    """Use paired slots, not totals. Fail closed on absent, stale or partial evidence."""
    service = doc['service']
    scene = service['scenario']
    records = image_records(doc.get('image_cache', []))
    by_id = {r['id']: r for r in records}
    if len(by_id) != len(records):
        return dict(state='duplicate')
    slots, seen, reported = [], set(), 0
    for pair in doc['pairs']:
        for base, candidate in zip(pair['baseline'], pair['candidate']):
            a, b = prefix(base), prefix(candidate)
            if a is None or b is None:
                if scene != 'text' or a != b:
                    return dict(state='missing_prefix')
            else:
                reported += 1
                if a != b or (scene in ('new', 'mixed') and a[1] != 0):
                    return dict(state='prefix_mismatch')
            slot = [a[1] if a is not None else None]
            if base['role'] == 'image':
                observations = []
                for side, row in (('baseline', base), ('candidate', candidate)):
                    record = by_id.pop(row['id'], None)
                    if not record:
                        return dict(state='missing_image')
                    if (record['revision'] != service[side] or
                            record['input'].lower() != row['input'].lower()):
                        return dict(state='wrong_binding')
                    observations.append((record['image_sha256'].lower(),
                                         record['lookups'], record['hits']))
                image, count, hits = observations[0]
                if (observations[0] != observations[1] or
                        (scene == 'new' and hits != 0) or (scene == 'replay' and hits != count)):
                    return dict(state='image_mismatch')
                if scene == 'new' and image in seen:
                    return dict(state='repeated_image')
                seen.add(image)
                slot.extend((count, hits))
            slots.append(slot)
    if by_id:
        return dict(state='extra_image')
    if reported not in (0, len(slots)):
        return dict(state='missing_prefix')
    # Bind each position's cached-token and image-hit counts, never the image IDs.
    digest = sha256(json.dumps(slots, separators=(',', ':')).encode()).hexdigest()
    return dict(state='matched' if reported else 'unobserved_text', profile_sha256=digest,
                prefix_pairs=reported, image_pairs=len(records)//2)
