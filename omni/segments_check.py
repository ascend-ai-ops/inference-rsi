"""Score fixed route observations without calling either routing implementation."""
from collections import Counter


MEDIA = {'image', 'audio', 'video', 'mixed', 'inline', 'audio_bytes'}
VALID = {
    'strict': {'text'},
    'media': MEDIA,
    'invalid': {'invalid'},
    'ambiguous': MEDIA | {'text', 'tokens', 'tts', 'invalid'},
    'other': {'tokens', 'tts', 'text'},
}
FIELDS = {'case', 'reference', 'expected', 'before', 'after'}


def stats(rows):
    if type(rows) is not list:
        raise ValueError('missing route observations')
    counts = Counter()
    old_rejected, rejected, old_violations, violations = [], [], [], []
    for i, row in enumerate(rows, 1):
        if type(row) is not dict or set(row) != FIELDS:
            raise ValueError('incomplete observation')
        if type(row['case']) is not int or row['case'] != i:
            raise ValueError('incorrect case numbering')
        if any(type(row[key]) is not str for key in FIELDS - {'case'}):
            raise ValueError('invalid field type')
        label = row['expected']
        if label not in VALID or row['reference'] not in VALID[label]:
            raise ValueError('unknown or inconsistent reference')
        counts[label] += 1
        for key, denied, unsafe in (('before', old_rejected, old_violations),
                                    ('after', rejected, violations)):
            if row[key] not in ('text', 'ordinary'):
                raise ValueError('invalid decision')
            if label == 'strict' and row[key] == 'ordinary':
                denied.append(i)
            elif label != 'strict' and row[key] == 'text':
                unsafe.append(i)
    eligible = counts['strict']
    return dict(count=len(rows), eligible=eligible,
                before_accepted=eligible-len(old_rejected), after_accepted=eligible-len(rejected),
                before_rejected_text=old_rejected, before_violations=old_violations,
                rejected_text=rejected, violations=violations, by_expected=dict(counts))


def verify(doc):
    if type(doc) is not dict or not {'regression', 'holdout'} <= doc.keys():
        raise ValueError('both cohorts required')
    reg = stats(doc['regression'])
    held = stats(doc['holdout'])
    # Case numbers only authenticate the known baseline. All predictions are
    # judged by the same strict-label rule in both cohorts.
    if (reg['count'] != 47 or reg['eligible'] != 8 or reg['before_violations']
            or reg['before_rejected_text'] != [5, 6]):
        raise ValueError('original 47-case baseline not reproduced')
    required = {'strict', 'media', 'ambiguous', 'invalid'}
    if not required <= held['by_expected'].keys() or held['before_accepted']:
        raise ValueError('incomplete or ineligible holdout')
    failed = any(group['rejected_text'] or group['violations'] for group in (reg, held))
    return dict(verdict='refuted' if failed else 'supported', regression=reg, holdout=held)
