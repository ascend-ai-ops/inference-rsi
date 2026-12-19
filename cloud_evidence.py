"""Offline comparison of CPU workflow artifacts with a local synthetic smoke run."""
import io
import json
import re
import struct
import zipfile
import zlib


RUNNERS = {'omni-ubuntu-24.04': 'x86_64', 'omni-ubuntu-24.04-arm': 'aarch64'}
MAX_ARCHIVE = 8 * 1024 * 1024
MAX_MEMBER = 256 * 1024


def _read(archive, entry):
    if (entry.file_size > MAX_MEMBER or entry.compress_type not in
            (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
        raise ValueError('unsupported member')
    with archive.open(entry) as f:
        data = f.read(MAX_MEMBER + 1)
    if len(data) != entry.file_size:
        raise ValueError('invalid size')
    return data.decode('utf-8')


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate JSON key')
    return obj


def _parse(data):
    if not isinstance(data, bytes) or len(data) > MAX_ARCHIVE:
        raise ValueError('invalid archive')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 256 or sum(e.file_size for e in entries) > 32 * 1024 * 1024:
            raise ValueError('excess archive size')
        # A fresh matrix job produces exactly one cycle. Never choose among stale runs.
        report, = [e for e in entries if e.filename in ('cloud.json', 'runs/cloud.json')]
        tests, = [e for e in entries if e.filename.endswith('/tests.txt')]
        prefix = report.filename[:-len('cloud.json')]
        if not re.fullmatch(prefix + r'[a-zA-Z0-9_-]+/tests\.txt', tests.filename):
            raise ValueError('invalid layout')
        doc = json.loads(_read(archive, report), object_pairs_hook=_unique)
        log = _read(archive, tests).replace('\r\n', '\n')
    # unittest writes its summary to stderr. Buffered stdout can follow the verdict.
    match = re.search(r'^Ran ([1-9][0-9]{0,7}) tests? in [0-9]+(?:\.[0-9]+)?s\n\n'
                      r'OK(?: \(skipped=([0-9]{1,8})\))?$', log, re.M)
    if (not match or re.findall(r'^(Ran|OK|FAILED|FAIL|ERROR)\b', log, re.M) != ['Ran', 'OK']
            or not isinstance(doc, dict)):
        raise ValueError('invalid summary')
    total, skipped = int(match[1]), int(match[2] or '0')
    if total <= skipped:
        raise ValueError('no executed tests')
    return doc, total, skipped


def _canonical(value):
    # Python considers False and 0 equal. Compare the JSON types as well.
    return json.dumps(value, sort_keys=True, allow_nan=False)


def validate(archives, head, expected):
    """Return summaries by architecture or raise ValueError without echoing log data.

    The caller binds the two archives to one successful run and supplies smoke().
    Only the two selected members of each ZIP are read, in memory.
    """
    if not isinstance(archives, dict) or set(archives) != set(RUNNERS):
        raise ValueError('Expected exactly two CPU workflow artifacts')
    if not isinstance(head, str) or not re.fullmatch('[0-9a-f]{40}', head):
        raise ValueError('Expected a full commit SHA')
    if not isinstance(expected, dict) or not expected:
        raise ValueError('Missing local smoke result')
    reference = _canonical(expected)
    result = {}
    for name, arch in RUNNERS.items():
        try:
            doc, tests, skipped = _parse(archives[name])
            matched = _canonical(doc.get('ops')) == reference
        except (ValueError, RuntimeError, OSError, EOFError, zipfile.BadZipFile,
                struct.error, zlib.error, OverflowError):
            raise ValueError(f'{arch}: invalid artifact or unittest summary') from None
        if doc.get('arch') != arch or doc.get('commit') != head:
            raise ValueError(f'{arch}: architecture or commit mismatch')
        if not matched:
            raise ValueError(f'{arch}: smoke result mismatch')
        result[arch] = dict(artifact=name, arch=arch, commit=head, tests=tests,
                            skipped=skipped, ops=doc['ops'])
    return result
