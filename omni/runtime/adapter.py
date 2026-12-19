import ctypes as ct,numpy as np,inspect,textwrap,types,hashlib
from pathlib import Path
lib=ct.CDLL(str(Path(__file__).with_name('norm.so')))
lib.normalize.argtypes=[ct.c_void_p,ct.c_void_p,ct.c_size_t,ct.c_void_p,ct.c_int]
lib.normalize.restype=None
def create(img):
 fn=type(img).preprocess
 assert hashlib.sha256(Path(inspect.getfile(fn)).read_bytes()).hexdigest()=='3a1f017339b92c2fa768d7737db76cc4689d2280b68a71866b06f7dedc8ac1c2'
 assert np.array_equal(img.mean,[.5]*3) and np.array_equal(img.std,[.5]*3)
 source=textwrap.dedent(inspect.getsource(fn))
 a=source.index('            image_patches = [to_numpy_array')
 b=source.index('            image_patches = [\n                to_channel_dimension_format',a)
 old=source[a:b]
 source=source[:a]+'''            if fast(self, image_patches, input_data_format):
                image_patches = [single(to_numpy_array(p)) for p in image_patches]
            else:
'''+textwrap.indent(old,'    ')+source[b:]
 state=[0,0]
 def fast(s,patches,fmt):
  return (state[0] and str(getattr(fmt,'value',fmt))=='channels_last'
    and np.array_equal(s.mean,[.5]*3)and np.array_equal(s.std,[.5]*3)
    and all(getattr(p,'mode',None)=='RGB'for p in patches))
 x=np.repeat(np.arange(256,dtype=np.uint8)[:,None,None],3,axis=2)
 y=img.normalize(image=x.astype(np.float32)/255,mean=img.mean,std=img.std,input_data_format='channels_last')
 assert y.dtype==np.float32 and np.all(y==y[:,:,:1])
 table=y[:,0,0].copy()
 def single(arr):
  assert arr.dtype==np.uint8 and arr.flags.c_contiguous and arr.ndim==3 and arr.shape[-1]==3
  out=np.empty(arr.shape,dtype=np.float32)
  lib.normalize(arr.ctypes.data,out.ctypes.data,arr.size,table.ctypes.data,state[0])
  state[1]+=1
  return out
 for m in (1,2):
  state[0]=m
  assert single(x).tobytes()==y.tobytes()
  for n in range(1,33):assert single(x[:n]).tobytes()==y[:n].tobytes()
 state[:]=[0,0]
 import time
 a=source.index('            if fast(self, image_patches')
 b=source.index('            image_patches = [\n                to_channel_dimension_format',a)
 source=source[:a]+'            _ns0=_tick()\n'+source[a:b]+'            _capture.append((_ns0,_tick()))\n'+source[b:]
 env=dict(fn.__globals__,fast=fast,single=single,_tick=time.monotonic_ns,_capture=state)
 exec(compile(source,'<normpass>','exec'),env)
 return types.MethodType(env['preprocess'],img),state
