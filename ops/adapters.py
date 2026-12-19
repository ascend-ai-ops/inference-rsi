"""Convert local ops-sse-v1 traces to ops-waves-v1 without retaining SSE text.

Each event is [monotonic_ns, "data: ..."]. Capture on one clock, including
[DONE]. First nonempty text marks TTFT. Token counts come from final usage
even when a server batches several tokens in one chunk.
"""
import hashlib
import json
import re

from loop import check
from .service import times


def _object(items):
    # Duplicate keys could silently replace content, usage or an error.
    obj = dict(items)
    check(len(obj) == len(items), 'duplicate SSE field')
    return obj


def _piece(choice):
    check(isinstance(choice, dict), 'invalid SSE choice')
    if 'index' in choice:
        check(type(choice['index']) is int and choice['index'] == 0, 'expected choice index zero')
    finish = choice.get('finish_reason')
    check(finish in (None, 'stop', 'length') and choice.get('error') is None,
          'failed or unsupported choice')
    delta = choice.get('delta')
    check(delta is None or isinstance(delta, dict), 'invalid chat delta')
    check(delta is None or 'text' not in choice, 'ambiguous text')
    source = delta if delta is not None else choice
    check(source.get('role') in (None, 'assistant') and source.get('error') is None,
          'unexpected role or error in delta')
    for key in ('tool_calls', 'function_call', 'refusal', 'reasoning', 'reasoning_content'):
        check(source.get(key) in (None, '', []), 'unsupported non-text output')
    text = source.get('content' if delta is not None else 'text')
    check(text is None or isinstance(text, str), 'invalid text')
    check(delta is not None or text is not None or finish, 'missing text or delta')
    return text, finish


def _request(row):
    check(isinstance(row, dict) and isinstance(row.get('id'), str) and row['id'].strip(),
          'missing request id')
    check(row.get('error') is None and row.get('failed', False) is False, 'failed request')
    check(row.get('role') in ('text', 'short', 'long', 'image'), 'unknown request role')
    digest = row.get('input')
    check(isinstance(digest, str) and re.fullmatch('[0-9a-fA-F]{64}', digest),
          'input must be a SHA-256 hex digest')
    previous = row.get('start_ns')
    check(type(previous) is int and previous >= 0, 'invalid start time')
    check(isinstance(row.get('events'), list), 'missing event list')
    output = hashlib.sha256()
    stream_id = first = end = finish = tokens = None
    last_count = 0
    for event in row['events']:
        check(end is None, 'event after DONE')
        check(isinstance(event, list) and len(event) == 2, 'invalid event')
        ns, line = event
        check(type(ns) is int and ns >= previous, 'unordered SSE clock')
        previous = ns
        check(isinstance(line, str) and line.startswith('data:'), 'expected SSE data line')
        payload = line[5:].strip()
        if payload == '[DONE]':
            end = ns
            continue
        try:
            chunk = json.loads(payload, object_pairs_hook=_object)
        except (ValueError, RecursionError):
            raise ValueError('invalid SSE JSON') from None
        check(isinstance(chunk, dict) and chunk.get('error') is None
              and chunk.get('object') != 'error', 'server error or invalid SSE chunk')
        if 'id' in chunk:
            check(isinstance(chunk['id'], str) and chunk['id']
                  and stream_id in (None, chunk['id']), 'invalid or changing stream id')
            stream_id = chunk['id']
        choices, usage = chunk.get('choices', []), chunk.get('usage')
        check(isinstance(choices, list) and len(choices) <= 1, 'expected single-choice stream')
        if choices:
            check(finish is None, 'choice after finish')
            text, finish = _piece(choices[0])
            if text:
                if first is None:
                    first = ns
                try:
                    output.update(text.encode('utf-8'))
                except UnicodeEncodeError:
                    raise ValueError('invalid SSE text encoding') from None
        else:
            check(finish and usage is not None, 'unexpected empty choice list')
        if usage is not None:
            check(isinstance(usage, dict), 'invalid usage')
            count = usage.get('completion_tokens')
            check(type(count) is int and count >= last_count and tokens in (None, count),
                  'missing or inconsistent completion token count')
            last_count = count
            if finish:
                tokens = count
    check(first is not None and finish and tokens is not None and end is not None,
          'missing text, finish, final usage or DONE')
    result = dict(id=row['id'], role=row['role'], input=digest.lower(), output=output.hexdigest(),
                  finish=finish, tokens=tokens, start_ns=row['start_ns'], first_ns=first, end_ns=end)
    times(result)
    return result


def _fields(source, names):
    check(isinstance(source, dict) and all(type(source.get(k)) in (str, int) for k in names),
          'invalid capture metadata')
    return {key: source[key] for key in names}


def convert(doc):
    """Return sanitized waves. Pass the result to contract.evaluate for pair/SLO checks."""
    check(isinstance(doc, dict) and doc.get('schema') == 'ops-sse-v1', 'unsupported SSE format')
    service = _fields(doc.get('service'), ('engine', 'model', 'platform', 'device', 'workload',
                      'environment', 'baseline', 'candidate', 'scenario', 'cores', 'devices',
                      'concurrency'))
    result = dict(schema='ops-waves-v1', service=service, pairs=[])
    if 'nodes' in doc:
        check(isinstance(doc['nodes'], list), 'invalid node list')
        fields = ('node', 'platform', 'device', 'free_cores', 'free_devices')
        result['nodes'] = [_fields(node, fields) for node in doc['nodes']]
    check(isinstance(doc.get('pairs'), list) and doc['pairs'], 'missing pairs')
    for raw in doc['pairs']:
        pair = _fields(raw, ('round', 'order'))
        for arm in ('baseline', 'candidate'):
            check(isinstance(raw.get(arm), list) and raw[arm], 'missing wave')
            pair[arm] = [_request(row) for row in raw[arm]]
        result['pairs'].append(pair)
    return result
