"""Local evidence pipeline. Only derived metrics and identifiers leave the parser."""
from hashlib import sha256
import json

from loop import check
from .adapters import convert
from .decision import evaluate_suite


def read(path):
    def unique(pairs):
        check(len(dict(pairs)) == len(pairs), 'duplicate JSON field')
        return dict(pairs)

    def invalid(_):
        raise ValueError('invalid JSON number')

    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique, parse_constant=invalid)


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()
    return sha256(raw).hexdigest()


def normalize(doc):
    if doc['schema'] == 'ops-sse-v1':
        return convert(doc)
    check(doc['schema'] == 'ops-waves-v1', 'unknown evidence schema')
    return doc


def evaluate_documents(bundle, policy):
    """Recompute a review and retain its normalized documents for local comparisons."""
    check(bundle['schema'] == 'ops-suite-v1', 'unknown suite schema')
    check(bundle['source'] in ('synthetic', 'recorded'), 'unknown source')
    check(isinstance(bundle['documents'], list), 'invalid document list')
    docs = [normalize(doc) for doc in bundle['documents']]
    required = bundle['required_scenarios']
    result = evaluate_suite(docs, policy, required)
    check(result['state'] in ('hold', 'manual_review') and result['auto_promote'] is False,
          'unexpected decision')
    receipt = dict(schema='ops-review-v1', source=bundle['source'],
                   inputs_sha256=fingerprint(bundle), policy_sha256=fingerprint(policy),
                   required_scenarios=required, review=result, auto_promote=False)
    return receipt, docs


def run(bundle, policy):
    return evaluate_documents(bundle, policy)[0]


def verified_documents(bundle, policy, receipt):
    """Return the exact normalized rows used for recomputation, for local joins only."""
    expected, docs = evaluate_documents(bundle, policy)
    check(fingerprint(receipt) == fingerprint(expected), 'service review drift')
    return expected, docs


def verify(bundle, policy, receipt):
    return verified_documents(bundle, policy, receipt)[0]
