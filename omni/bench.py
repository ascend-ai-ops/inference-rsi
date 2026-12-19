"""Mixed image + streaming text experiment against an isolated local Omni server.

Run beside score.py. Use a fresh --dir per experiment, with the service's
variant, events, cpu.events, and service.log in that same directory. Configure
the thinker's disable_radix_cache=true; verify actual zero hits from Prefill.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from . import score
else:
    import score

clock = time.monotonic_ns
SIZE = (1152, 768)


def request(content, limit):
    # Key order matches the earlier image and text request serializers.
    obj = dict(messages=[dict(role="user", content=content)], temperature=0, stream=True)
    opts = dict(include_usage=True)
    if isinstance(content, list):
        obj.update(max_tokens=limit, modalities=["text"], stream_options=opts)
    else:
        obj.update(stream_options=opts, max_tokens=limit, modalities=["text"])
    return json.dumps(obj, ensure_ascii=False).encode()


def assets(root):
    from PIL import Image
    models = root / 'models' / 'MiniCPM-o-4_5' / 'assets'
    sources = root / 'sources' / 'sglang-c7703591'
    files = [models / 'highway.png', models / 'fossil.png']
    for name in ('cat.jpeg', 'dog.jpeg', 'architecture-deployment.png',
                 'dpa.png', 'adoption.png', 'example_image.png'):
        matches = sorted(sources.rglob(name))
        if not matches:
            raise FileNotFoundError(f"missing asset {name}, use --images synthetic on both hosts")
        files.append(matches[0])
    images = []
    for path in files:
        with Image.open(path) as source:
            rgba = source.convert('RGBA')
        rgb = Image.new('RGB', rgba.size, 'white')
        rgb.paste(rgba, mask=rgba.getchannel('A'))
        images.append(rgb)
    return images


def picture(images, j, warm=False):
    from PIL import Image, ImageDraw
    if warm:
        im = Image.new('RGB', SIZE, (111, j*28, 91))
    elif images:
        src = images[j % 8]
        w, h = src.size
        k = j // 8
        box = (int(w*.045*k), int(h*.04*k), w-int(w*.018*k), h-int(h*.02*k))
        im = src.crop(box).resize(SIZE, Image.Resampling.BICUBIC)
    else:
        # Deterministic geometric scene. No external assets, no fonts.
        im = Image.new('RGB', SIZE, (20, 84, 120))
        draw = ImageDraw.Draw(im)
        for i in range(240):
            x, y = (191*i + 23*j) % 1130, (97*i + 17*j) % 746
            draw.rectangle((x, y, x+20, y+20), fill=(i, 240-i, (j+i)%256))
        draw.ellipse((250, 60, 898, 708), fill=((j*97)%256, (j*41)%256, (j*11)%256))
    buf = io.BytesIO()
    im.save(buf, format='JPEG', quality=90, subsampling=2)
    url = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()
    return request([dict(type='image_url', image_url={'url': url}),
                    dict(type='text', text='图中主要内容是什么？只回答一个词。')], 8)


def receive(url, payload, target, begin=None):
    req = urllib.request.Request(url + '/v1/chat/completions', payload,
                                 {'Content-Type': 'application/json'})
    row = dict(sha=hashlib.sha256(payload).hexdigest(), target=target, items=[])
    time.sleep(max(0, (target-clock()) / 1e9))
    row['start'] = clock()
    with urllib.request.urlopen(req, timeout=120) as response:
        for line in response:
            stamp = clock()
            if not line.startswith(b'data:'):
                continue
            chunk = line[5:].strip()
            if chunk == b'[DONE]':
                row['end'] = stamp
                break
            part = json.loads(chunk)
            rid = part['id'].removeprefix('chatcmpl-')
            if row.setdefault('rid', rid) != rid:
                raise ValueError('SSE id changed within request')
            if part.get('usage'):
                row['usage'] = part['usage']
            for c in part['choices']:
                if c.get('finish_reason'):
                    row['finish'] = c['finish_reason']
                token = c.get('delta', {}).get('content')
                if token:
                    row['items'].append([stamp, token])
                    if begin is not None:
                        begin.set()
    return row


def switch(folder, mode):
    path = folder / 'variant.next'
    path.write_text(mode)
    path.replace(folder / 'variant')


def tail(path, offset):
    if not path.exists() and offset == 0:
        return []
    with path.open('rb') as fp:
        fp.seek(offset)
        return fp.read().decode(errors='replace').splitlines()


def wave(args, pool, n, mode, inputs):
    folder = args.dir
    switch(folder, mode)
    offsets = {p: p.stat().st_size if p.exists() else 0 for p in
               [folder / name for name in ('events', 'cpu.events', 'service.log', 'stages.raw')]}
    begin = threading.Event()
    long = pool.submit(receive, args.url, inputs[0], clock()+20_000_000, begin)
    if not begin.wait(30):
        if long.done():
            long.result()
        raise TimeoutError('no first text chunk from long request after 30s')
    t = clock() + 20_000_000
    images = [pool.submit(receive, args.url, data, t) for data in inputs[2:]]
    short = pool.submit(receive, args.url, inputs[1], t+90_000_000)
    rows = [long.result(), short.result()] + [f.result() for f in images]

    def read(name):
        path = folder / name
        return tail(path, offsets[path])

    for _ in range(20):
        prefill = [line[line.index('Prefill batch'):] for line in read('service.log')
                   if 'Prefill batch' in line and '#new-seq' in line]
        if sum(b[0] for b in score.batches(prefill)) >= len(rows):
            break
        time.sleep(.05)
    stages = {}
    for line in read('stages.raw'):
        fields = line.split()
        if len(fields) == 7 and fields[4] == rows[1]['rid']:
            stages.setdefault(fields[5]+'.'+fields[6], int(fields[0]))
    cpu = [json.loads(s) for s in read('cpu.events') if s.strip()]
    return dict(n=n, mode=mode, rows=rows, prefill=prefill, short_stages=stages,
                cpu=[{k:e[k] for k in ('tag','calls','start','end')} for e in cpu],
                events=[json.loads(s) for s in read('events') if s.strip()])


def run(args):
    from PIL import __version__ as pillow
    images = assets(args.root) if args.images == 'assets' else None
    texts = [request('从1开始逐个列出到500的全部整数，用中文逗号隔开，不要说明。', 64),
             request('一加一等于几？仅回复数字。', 4)]
    for _ in range(args.health_wait):
        try:
            with urllib.request.urlopen(args.url+'/health', timeout=2) as r:
                if r.status == 200:
                    break
        except OSError:
            pass
        time.sleep(1)
    else:
        raise TimeoutError('isolated service unavailable')
    if not (args.dir/'service.log').is_file():
        raise FileNotFoundError('missing service.log for KV verification')
    variant = args.dir / 'variant'
    previous = variant.read_text() if variant.exists() else 'N'
    config = dict(rounds=args.rounds, images=args.images, pillow=pillow, size=SIZE,
                  version=score.VERSION, delay_ms=90, warmups_per_mode=1)
    with (args.dir/'bench.json').open('x') as out:
        json.dump(config, out, indent=2)
    try:
        with (args.dir/'mixed.raw').open('x') as out, ThreadPoolExecutor(6) as pool:
            for n in range(-1, args.rounds):
                data = texts + [picture(images, 4*max(n,0)+i, n<0) for i in range(4)]
                for mode in score.order(n):
                    result = wave(args, pool, n, mode, data)
                    print(json.dumps(result, ensure_ascii=False), file=out, flush=True)
                    os.fsync(out.fileno())
                    score.validate_wave(result)
                    print(f'round={n} mode={mode} requests=6', flush=True)
    finally:
        switch(args.dir, previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dir', required=True, type=Path)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--url', required=True)
    parser.add_argument('--rounds', type=int, choices=range(1, 17), default=8)
    parser.add_argument('--images', choices=['synthetic','assets'], default='assets')
    parser.add_argument('--health-wait', type=int, default=360)
    args = parser.parse_args()
    parsed = urllib.parse.urlparse(args.url)
    if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
        parser.error('use the dedicated loopback service')
    if any((args.dir/name).exists() for name in ['score.json', 'mixed.raw', 'bench.json']):
        parser.error('use a fresh isolated directory')
    try:
        run(args)
    except Exception as exc:
        score.write(args.dir, score.invalid(exc))
        raise
    return score.report(args.dir)


if __name__ == '__main__':
    raise SystemExit(main())
