"""Opt-in comparison for MiniCPM-o 4.5. No CUDA dependency."""
import ctypes as ct
import platform
from pathlib import Path

import numpy as np
import torch
from PIL import Image

ARM = platform.machine().lower() in ('arm64', 'aarch64')
MODES = ('cpu_lut', 'cpu_fused', 'device_math', 'device_lut', 'batch_lut',
         'pack_auto_math', 'pack_auto_lut', 'pack_neon_math', 'pack_neon_lut')


def pack_tensor(x, p):
    h, w, _ = x.shape
    return x.reshape(h//p, p, w, 3).permute(3, 1, 0, 2).contiguous().view(3, p, -1)


def _upload_tiles(tiles, device):
    """One HWC uint8 buffer per image. Different tile sizes share one storage."""
    if not tiles:
        return
    flat = [a.reshape(-1) for a in tiles]
    host = flat[0] if len(flat) == 1 else np.concatenate(flat)
    payload = torch.from_numpy(host).to(device)
    offset = 0
    for a in tiles:
        yield payload.narrow(0, offset, a.size).view(a.shape)
        offset += a.size


class PixelPath:
    def __init__(self, device, mode, library=None):
        self.device = torch.device(device)
        if mode not in MODES or ('neon' in mode and not ARM):
            raise ValueError(mode)
        self.mode = mode
        self.table = (np.arange(256, dtype=np.float32)/255 - .5)/.5
        self.lut = torch.from_numpy(self.table).to(device) if mode.endswith('_lut') and mode != 'cpu_lut' else None
        if mode.startswith(('pack_', 'cpu_')):
            lib = ct.CDLL(str(library or Path(__file__).with_name('pack.so')))
            self.lookup = lib.lookup_rgb
            self.lookup.argtypes = [ct.c_void_p,ct.c_void_p,ct.c_size_t,ct.c_void_p]
            self.lookup.restype = None
            self.pack = lib.pack_rgb
            self.pack.argtypes = [ct.c_void_p]*3 + [ct.c_size_t]*3 + [ct.c_int]
            self.pack.restype = ct.c_int

    def batch(self, tiles, p):
        # Keep the original per-tile Long, lookup and pack, including their order.
        for x in _upload_tiles(tiles, self.device):
            y = torch.index_select(self.lut,0,x.reshape(-1).long()).reshape(x.shape)
            yield pack_tensor(y,p)

    def __call__(self, a, p):
        if a.dtype != np.uint8 or not a.flags.c_contiguous or a.ndim != 3 or a.shape[-1] != 3:
            raise ValueError('expected contiguous HWC uint8 RGB')
        h, w, _ = a.shape
        if min(h,w,p) <= 0 or h%p or w%p:
            raise ValueError('unaligned patch dimensions')
        if self.mode == 'batch_lut':
            return next(self.batch([a], p))
        if self.mode == 'cpu_lut':
            rgb = np.empty(a.shape, dtype=np.float32)
            self.lookup(a.ctypes.data,rgb.ctypes.data,a.size,self.table.ctypes.data)
            target = np.empty((3,p,h//p,w),dtype=np.float32)
            target[...] = rgb.transpose(2,0,1).reshape(3,h//p,p,w).swapaxes(1,2)
            return torch.from_numpy(target.reshape(3,p,-1)).to(self.device)
        packed = not self.mode.startswith('device_')
        if packed:
            tag = 2 if self.mode == 'cpu_fused' else int('neon' in self.mode)
            out = np.empty((3,p,(h//p)*w), dtype=np.float32 if tag==2 else np.uint8)
            rc = self.pack(a.ctypes.data,out.ctypes.data,self.table.ctypes.data,h,w,p,tag)
            if rc:
                raise RuntimeError(rc)
            x = torch.from_numpy(out).to(self.device)
            if tag == 2:
                return x
        else:
            x = torch.from_numpy(a).to(self.device)
        if self.mode.endswith('_lut'):
            y = torch.index_select(self.lut,0,x.reshape(-1).long()).reshape(x.shape)
        else:
            y = (x.float()/255.0 - 0.5)/0.5
        return y if packed else pack_tensor(y,p)


class AscendImages:
    def __init__(self, original, geometry, device, mode):
        self.original, self.g, self.device = original, geometry, device
        self.path = PixelPath(device, mode)
        self.calls = 0

    @torch.inference_mode()
    def __call__(self, images=None, do_pad=True, max_slice_nums=1, return_tensors='pt'):
        def fallback():
            return self.original(images=images,do_pad=do_pad,
                                 max_slice_nums=max_slice_nums,return_tensors=return_tensors)
        g = self.g
        if (return_tensors != 'pt' or not np.array_equal(g.mean,[.5]*3)
                or not np.array_equal(g.std,[.5]*3)):
            return fallback()
        if isinstance(images,Image.Image):
            batches = [[images]]
        elif isinstance(images,list) and images:
            batches = [images] if isinstance(images[0],Image.Image) else images
        else:
            return fallback()
        if any(not isinstance(b,list) or not b or
               not all(isinstance(i,Image.Image) for i in b) for b in batches):
            return fallback()
        result = dict(pixel_values=[],image_sizes=[],tgt_sizes=[])
        p = g.patch_size
        for batch in batches:
            packed, sizes = [], []
            for image in batch:
                if self.path.mode == 'batch_lut':
                    tiles = [np.array(tile, order='C') for tile in
                             g.get_sliced_images(image.convert('RGB'), max_slice_nums)]
                    for a in tiles:
                        if (a.dtype != np.uint8 or a.ndim != 3 or a.shape[-1] != 3 or
                                min(a.shape[:2]) <= 0 or a.shape[0] % p or a.shape[1] % p):
                            return fallback()
                        sizes.append((a.shape[0]//p, a.shape[1]//p))
                    packed.extend(self.path.batch(tiles, p))
                    continue
                for tile in g.get_sliced_images(image.convert('RGB'),max_slice_nums):
                    a = np.array(tile,order='C')
                    if a.shape[0]%p or a.shape[1]%p:
                        return fallback()
                    packed.append(self.path(a,p))
                    sizes.append((a.shape[0]//p,a.shape[1]//p))
            result['pixel_values'].append(packed)
            result['tgt_sizes'].append(torch.tensor(sizes,dtype=torch.int64))
            result['image_sizes'].append([im.size for im in batch])
        self.calls += 1
        return result
