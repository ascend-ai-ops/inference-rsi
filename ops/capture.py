"""Read a caller-owned, timeout-bounded HTTP response. No endpoint or payload storage."""
import time

from loop import check
from .adapters import request

MAX_LINE = 256 * 1024
MAX_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 32768


def _frames(response, clock):
    """Accept one UTF-8 data line per SSE event. Time each completed frame."""
    total = 0
    count = 0
    pending = None
    while True:
        raw = response.readline(MAX_LINE + 1)
        check(raw, 'truncated event stream')
        total += len(raw)
        check(total <= MAX_BYTES and len(raw) <= MAX_LINE and raw.endswith(b'\n'),
              'oversized or incomplete event stream')
        try:
            line = raw.removesuffix(b'\n').removesuffix(b'\r').decode('utf-8')
        except UnicodeDecodeError:
            raise ValueError('invalid SSE encoding') from None
        check('\r' not in line, 'invalid SSE line ending')
        if line.startswith(':'):
            continue
        if line:
            check(line.startswith('data:') and pending is None, 'expected one SSE data line')
            pending = line
        elif pending is not None:
            count += 1
            check(count <= MAX_EVENTS, 'too many SSE events')
            yield [clock(), pending]
            if pending[5:].strip() == '[DONE]':
                return
            pending = None


def capture(response, *, request_id, role, input_sha256, start_ns, clock=time.monotonic_ns):
    """Return an ops-waves-v1 row. Start timing before sending the request.

    The caller owns the HTTP response, must provide a read timeout and close
    the response after [DONE]. Network setup and prompt handling stay outside.
    """
    check(response.status == 200, 'unsuccessful streaming response')
    content_type = response.getheader('Content-Type', '').partition(';')[0].strip().lower()
    check(content_type == 'text/event-stream', 'expected SSE media type')
    check(response.getheader('Content-Encoding', 'identity').lower() == 'identity',
          'compressed stream unsupported')
    metadata = dict(id=request_id, role=role, input=input_sha256, start_ns=start_ns)
    return request(metadata, _frames(response, clock))
