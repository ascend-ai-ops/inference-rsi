"""Run with --structural (stdlib), with CPU torch, or with --device npu:0 --processor PATH."""
import argparse
import ast
import hashlib
import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
MODULE = HERE / ('candidate.py' if (HERE / 'candidate.py').exists() else 'affinity14.py')
PROCESSOR_SHA = '3a1f017339b92c2fa768d7737db76cc4689d2280b68a71866b06f7dedc8ac1c2'
SIZES = [(224,224),(448,448),(672,672),(896,896),(1344,1344),(896,672),
         (672,896),(1152,768),(768,1152),(1280,720),(1920,1080),(1080,1920),
         (3840,2160),(1600,400),(400,1600)]


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def structural():
    """Exercise the real split logic on stdlib stand-ins, never infer numerical correctness."""
    code = ast.parse(MODULE.read_bytes())
    helper = next(n for n in code.body if isinstance(n, ast.FunctionDef) and n.name == '_upload_tiles')
    original = HERE.parent.parent / 'tests/omni_gil/size16/E/affinity14.py'
    if original.is_file():
        class RemoveBatch(ast.NodeTransformer):
            def visit_FunctionDef(self, n):
                return None if n.name in ('batch','_upload_tiles') else self.generic_visit(n)
            def visit_If(self, n):
                return None if "'batch_lut'" in ast.unparse(n.test) else self.generic_visit(n)
            def visit_Constant(self, n):
                return None if n.value == 'batch_lut' else n
        stripped = RemoveBatch().visit(ast.parse(MODULE.read_bytes()))
        check(ast.dump(stripped) == ast.dump(ast.parse(original.read_bytes())), 'old path changed')
    copies = []
    class Buffer(list):
        def to(self, device):
            copies.append((device, len(self)))
            return self
        def narrow(self, axis, offset, size):
            check(axis == 0, 'axis')
            return Buffer(self[offset:offset+size])
        def view(self, shape):
            check(len(self) == math.prod(shape), 'shape')
            return tuple(self), shape
    class Tile:
        def __init__(self, shape, start):
            self.shape, self.size = shape, math.prod(shape)
            self.values = tuple((start+i) % 256 for i in range(self.size))
        def reshape(self, size):
            check(size == -1, 'flat')
            return self.values
    ns = dict(torch=SimpleNamespace(from_numpy=Buffer),
              np=SimpleNamespace(concatenate=lambda xs: sum(xs, ())))
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'upload', 'exec'), ns)
    for count in (0,1,7,9):
        copies.clear()
        tiles = [Tile((14,14*(i+1),3),i*41) for i in range(count)]
        out = list(ns['_upload_tiles'](tiles, 'stub'))
        check(out == [(a.values,a.shape) for a in tiles], 'tile range or order')
        expected = [('stub',sum(a.size for a in tiles))] if count else []
        check(copies == expected, 'upload count')
    return {'structural':'ok','old_path_checked':original.is_file(),'device_checked':False}


def geometry(path, np, Image):
    if path is None:
        class Fixtures:
            patch_size = 14
            mean = std = [.5]*3
            def get_sliced_images(self, image, limit):
                return [image] + [image.crop((x,0,x+14,28)) for x in range(0,84,14)][:limit-1]
            def reshape_by_patch(self, arr):
                c,h,w = arr.shape
                return np.concatenate([arr[:,i:i+14,:] for i in range(0,h,14)],axis=2)
        return Fixtures()
    raw = path.read_bytes()
    check(hashlib.sha256(raw).hexdigest()==PROCESSOR_SHA, 'processor version mismatch')
    c = next(n for n in ast.parse(raw).body if isinstance(n,ast.ClassDef)
             and n.name=='MiniCPMVImageProcessor')
    c.bases = []
    names = ('__init__ ensure_divide find_best_resize get_refine_size split_to_patches '
             'slice_image get_sliced_images get_sliced_grid reshape_by_patch').split()
    c.body = [n for n in c.body if isinstance(n,ast.FunctionDef) and n.name in names]
    ns = dict(math=math, np=np, Image=Image)
    exec(compile(ast.Module(body=[c],type_ignores=[]),'geometry','exec'),ns)
    return ns['MiniCPMVImageProcessor']()


def verify(device, processor):
    import numpy as np
    from PIL import Image
    import torch
    if device.startswith('npu'):
        import torch_npu
        torch.npu.set_device(device)
        check(processor is not None, 'NPU validation requires the pinned processor')
    torch.set_num_threads(1)
    spec = importlib.util.spec_from_file_location('rsi_candidate', MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    g = geometry(processor, np, Image)
    rng = np.random.default_rng(14)
    dims = SIZES if processor else [(84,28),(98,42),(112,56)]
    images = [Image.fromarray(rng.integers(0,256,(h,w,3),dtype=np.uint8)) for w,h in dims]
    batches = [images[:2],images[2:]]
    paths = {m:module.AscendImages(lambda **kw: None,g,device,m)
             for m in ('device_lut','batch_lut')}
    totals = {m:0 for m in paths}
    count = 0
    for i,batch in enumerate(batches):
        limit = 9 if processor or i else 1
        refs = []
        for im in batch:
            for tile in g.get_sliced_images(im,limit):
                arr = (np.array(tile,dtype=np.float32)/255-.5)/.5
                refs.append((g.reshape_by_patch(arr.transpose(2,0,1)),
                             [tile.height//g.patch_size,tile.width//g.patch_size]))
        count += len(refs)
        for mode,path in paths.items():
            sizes = []
            from_numpy = torch.from_numpy
            def observe(a):
                if a.dtype == np.uint8:
                    sizes.append(a.size)
                return from_numpy(a)
            with patch.object(torch, 'from_numpy', observe):
                out = path([batch],max_slice_nums=limit)
            check(out and out['image_sizes']==[[im.size for im in batch]], 'image_sizes')
            check(out['tgt_sizes'][0].tolist()==[s for _,s in refs], 'tgt_sizes')
            check(len(refs)==len(out['pixel_values'][0]), 'tile count')
            expected = len(refs) if mode=='device_lut' else len(batch)
            check(len(sizes)==expected and sum(sizes)==sum(a.size for a,_ in refs), 'upload inputs')
            totals[mode] += len(sizes)
            for (ref,_),x in zip(refs,out['pixel_values'][0]):
                check(x.dtype==torch.float32 and x.device.type==torch.device(device).type, 'dtype/device')
                check(tuple(x.shape)==ref.shape and x.cpu().numpy().tobytes()==ref.tobytes(), 'layout/FP32')
            check(path(None) is None and path(images,return_tensors='np') is None, 'fallback')
    if processor:
        check(count==90, 'unexpected pinned geometry')
    return dict(status='ok', device=device, pinned=bool(processor), images=len(images),
                tiles=count, uint8_inputs=totals, sha256=hashlib.sha256(MODULE.read_bytes()).hexdigest())


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--structural',action='store_true')
    parser.add_argument('--processor',type=Path)
    parser.add_argument('--device',default='cpu')
    args=parser.parse_args()
    print(json.dumps(structural() if args.structural else verify(args.device,args.processor)))
