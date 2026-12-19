from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from pathlib import Path
from threading import Thread
from time import monotonic_ns
import unittest
from unittest.mock import patch

from . import capture, parity, pipeline, scenarios
from .adapters import STREAM_TIMING


def frame(obj):
    return ('data: '+json.dumps(obj, ensure_ascii=False)+'\r\n\r\n').encode()


STREAM = (b': ping\n\n' + frame(dict(choices=[dict(delta={'role':'assistant'})])) +
          frame(dict(choices=[dict(delta={'content':'回'})])) + b': keepalive\r\n' +
          frame(dict(choices=[dict(delta={'content':'答'}, finish_reason='stop')])) +
          frame(dict(choices=[], usage={'completion_tokens':2})) + b'data: [DONE]\n\n')


class Response(BytesIO):
    status = 200

    def __init__(self, value, **headers):
        super().__init__(value)
        self.headers = {'Content-Type':'text/event-stream; charset=utf-8', **headers}

    def getheader(self, key, default):
        return self.headers.get(key, default)


def read(response):
    return capture.capture(response, request_id='req', role='text', input_sha256='a'*64,
                           start_ns=0, clock=iter(range(1, 30)).__next__)


class CaptureTests(unittest.TestCase):
    def test_heartbeat_split_text_and_no_content_retained(self):
        result = read(Response(STREAM))
        self.assertEqual(result['output'], sha256('回答'.encode()).hexdigest())
        self.assertEqual((result['first_ns'], result['end_ns'], result['tokens']), (2, 5, 2))
        self.assertEqual(result['stream_timing'], dict(text_chunks=2, max_gap_ns=1, done_tail_ns=2))
        self.assertNotIn('回答', json.dumps(result, ensure_ascii=False))
        self.assertNotIn('events', result)

    def test_errors_and_bounds(self):
        failed = Response(STREAM)
        failed.status = 503
        for response in (failed, Response(STREAM[:-1]), Response(STREAM[:-14]),
                         Response(b'data: \xff\n\n'), Response(b'data: bad\n'+STREAM),
                         Response(b'event: error\n'+STREAM),
                         Response(STREAM, **{'Content-Type':'application/json'}),
                         Response(STREAM, **{'Content-Encoding':'gzip'})):
            with self.subTest(response=response), self.assertRaises(ValueError):
                read(response)
        for limit in ('MAX_BYTES', 'MAX_LINE', 'MAX_EVENTS'):
            with self.subTest(limit=limit), patch.object(capture, limit, 3), self.assertRaises(ValueError):
                read(Response(STREAM))

    def test_wire_to_service_decision(self):
        bundle = scenarios.fixture()
        policy = pipeline.read(Path(__file__).with_name('example_slo.json'))
        before = pipeline.run(bundle, policy)
        for doc in bundle['documents']:
            doc.update(schema='ops-waves-v1', timing=STREAM_TIMING)
            for pair in doc['pairs']:
                for arm in ('baseline','candidate'):
                    for i, row in enumerate(pair[arm]):
                        raw = b''.join((line+'\n\n').encode() for _,line in row['events'])
                        clock = iter(t for t,_ in row['events'])
                        pair[arm][i] = capture.capture(Response(raw), request_id=row['id'],
                            role=row['role'], input_sha256=row['input'], start_ns=row['start_ns'],
                            clock=clock.__next__)
        captured = pipeline.run(bundle, policy)
        self.assertEqual(before['review'], captured['review'])
        other = scenarios.fixture('sglang')
        checked = parity.compare(bundle, captured, other, pipeline.run(other, policy), policy)
        self.assertEqual(checked['state'], 'matched')

    def test_loopback_chunked_http(self):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.send_header('Transfer-Encoding','chunked')
                self.send_header('Connection','close')
                self.end_headers()
                # Split a Unicode code point between two HTTP chunks.
                first = STREAM.index('回'.encode())+1
                chunks = (STREAM[:first], STREAM[first:first+1], STREAM[first+1:])
                self.wfile.write(b''.join(b'%x\r\n'%len(c)+c+b'\r\n' for c in chunks)
                                 + b'0\r\n\r\n')

        with HTTPServer(('127.0.0.1',0), Handler) as server:
            server.timeout = 4
            worker = Thread(target=server.handle_request, daemon=True)
            worker.start()
            conn = HTTPConnection(*server.server_address, timeout=4)
            try:
                start = monotonic_ns()
                conn.request('GET','/synthetic')
                with conn.getresponse() as response:
                    row = capture.capture(response, request_id='http', role='text',
                                          input_sha256='a'*64, start_ns=start)
            finally:
                conn.close()
                worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(row['output'], sha256('回答'.encode()).hexdigest())
        self.assertLess(start, row['first_ns'])
        self.assertLess(row['first_ns'], row['end_ns'])
        timing = row['stream_timing']
        self.assertEqual(timing['text_chunks'], 2)
        self.assertEqual(timing['max_gap_ns'] + timing['done_tail_ns'], row['end_ns'] - row['first_ns'])
