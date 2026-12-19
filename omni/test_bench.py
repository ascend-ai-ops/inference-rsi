"""Local transport and replay check. All responses and counters are synthetic."""
import contextlib
import importlib.util
import io
import json
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import bench, score
else:
    import bench, score


class MockOmni(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def append(self, name, row):
        with self.server.lock:
            with (self.server.folder / name).open('a') as out:
                out.write(row+'\n')

    def do_GET(self):
        self.send_response(200 if self.path == '/health' else 404)
        self.end_headers()

    def do_POST(self):
        if self.path != '/v1/chat/completions':
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        limit = payload['max_tokens']
        tokens = {64:37, 8:489, 4:22}[limit]
        mode = (self.server.folder / 'variant').read_text()
        if limit == 8:
            url = payload['messages'][0]['content'][0]['image_url']['url']
            if not url.startswith('data:image/jpeg;base64,/9j/'):
                self.send_error(400)
                return
            start = time.monotonic_ns()
            time.sleep(.015)
            end = time.monotonic_ns()
            device = 'cpu' if mode in ('N','A') else 'npu:0'
            self.append('events', json.dumps(dict(start=start,end=end,mode=mode,
                                                  tiles=7,device=device)))
            if device == 'cpu':
                self.append('cpu.events',json.dumps(dict(start=start,end=end,tag=mode,
                                                        calls=7 if mode=='A' else 0)))
        hit = 1 if self.server.hit and limit == 8 else 0
        self.append('service.log',f'Prefill batch, #new-seq: 1, #new-token: {tokens-hit}, #cached-token: {hit}')
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.end_headers()
        chunk = dict(id='chatcmpl-'+uuid.uuid4().hex,
                     choices=[dict(delta=dict(content='test'), finish_reason='stop')],
                     usage=dict(prompt_tokens=tokens, completion_tokens=64 if limit==64 else 2))
        self.wfile.write(('data: '+json.dumps(chunk)+'\n\n').encode())
        self.wfile.flush()
        time.sleep(.2 if limit==64 else .002)
        self.wfile.write(b'data: [DONE]\n\n')


@unittest.skipUnless(importlib.util.find_spec('PIL'), 'Pillow required for synthetic JPEG')
class TestLocalTransport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder/'service.log').touch()
        (self.folder/'variant').write_text('N')
        server = ThreadingHTTPServer(('127.0.0.1',0),MockOmni)
        self.addCleanup(server.server_close)
        server.folder, server.lock, server.hit = self.folder, threading.Lock(), False
        task = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        task.start()
        self.addCleanup(task.join, 2)
        self.addCleanup(server.shutdown)
        self.server = server

    def run_client(self):
        url = f'http://127.0.0.1:{self.server.server_port}'
        args = ['bench.py', '--dir', str(self.folder), '--root', str(self.folder),
                '--images', 'synthetic', '--url', url, '--rounds', '1', '--health-wait', '2']
        # Exercise HTTP parsing independently of OS wakeup jitter on CI laptops.
        real_receive = bench.receive
        def synthetic_start(*a, **kw):
            row = real_receive(*a, **kw)
            row['start'] = row['target']
            return row
        with patch('sys.argv', args), patch.object(bench,'receive',synthetic_start), contextlib.redirect_stdout(io.StringIO()):
            return bench.main()

    def test_sse_to_raw_to_report(self):
        self.assertEqual(self.run_client(), 0)
        self.assertEqual((self.folder/'variant').read_text(),'N')
        waves = list(map(json.loads,(self.folder/'mixed.raw').read_text().splitlines()))
        self.assertEqual(len(waves),8)
        self.assertEqual({w['mode'] for w in waves[4:]},set(score.MODES))
        result = self.folder/'score.json'
        before = result.read_bytes()
        doc = json.loads(before)
        self.assertEqual(doc['status'],'inconclusive')  # one round cannot pass
        self.assertEqual(doc['cache_hits'],0)
        self.assertFalse(doc['auto_promote'])
        self.assertEqual(len(set(doc['output_hashes'].values())),1)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(score.report(self.folder),0)
        self.assertEqual(result.read_bytes(),before)

    def test_unexpected_hit_keeps_evidence_and_restores_previous_mode(self):
        self.server.hit = True
        (self.folder/'variant').write_text('device_lut')
        with self.assertRaisesRegex(ValueError,'nonzero KV hit'):
            self.run_client()
        self.assertEqual((self.folder/'variant').read_text(),'device_lut')
        self.assertEqual(json.loads((self.folder/'score.json').read_text())['status'],'invalid')
        self.assertEqual(len((self.folder/'mixed.raw').read_text().splitlines()),1)


if __name__ == '__main__':
    unittest.main()
