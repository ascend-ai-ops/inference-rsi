"""Score routing decisions against separately extracted request semantics."""
from collections import Counter


REQUIRED = {'text', 'image', 'audio', 'video', 'mixed', 'inline', 'audio_bytes', 'invalid'}
REFERENCES = REQUIRED | {'tokens', 'tts'}


def verify(rows):
    """Count decisions on the supplied corpus only. No service metrics are inferred."""
    if type(rows) is not list:
        raise ValueError('expected a list of route observations')
    counts = Counter()
    ambiguous_seen = False
    eligible = accepted = 0
    violations, rejected = [], []
    for index, row in enumerate(rows, 1):
        if type(row) is not dict or set(row) != {'case', 'reference', 'lane', 'ambiguous'}:
            raise ValueError('incomplete route observation')
        case, ref = row['case'], row['reference']
        ambiguous, lane = row['ambiguous'], row['lane']
        if (type(case) is not int or case != index or type(ambiguous) is not bool or
                type(ref) is not str or ref not in REFERENCES or lane not in ('text', 'ordinary')):
            raise ValueError('invalid route observation')
        counts[ref] += 1
        ambiguous_seen |= ambiguous
        if ref == 'text' and not ambiguous:
            eligible += 1
            if lane == 'text':
                accepted += 1
            else:
                rejected.append(case)
        elif lane == 'text':
            violations.append(case)

    if not REQUIRED.issubset(counts) or not ambiguous_seen or not eligible:
        verdict = 'undetermined'
    elif violations or not accepted:
        verdict = 'refuted'
    else:
        verdict = 'supported'
    return dict(verdict=verdict, count=len(rows), by_reference=dict(counts),
                eligible=eligible, accepted=accepted, violations=violations, rejected_text=rejected)
