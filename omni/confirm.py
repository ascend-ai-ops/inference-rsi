"""Out-of-search confirmation. Never installs the tested function."""
import platform
from pathlib import Path
from unittest.mock import patch
from omni import local_search as search

# Fixed before validation. Keep the original x86 entrypoint, including its compiler optimizations.
def select(machine):
    return 'unroll4' if machine in ('arm64','aarch64') else 'baseline'

def run(folder):
    arch=platform.machine()
    chosen=select(arch)
    ops,compiler=search.compile_ops(folder)
    ops['route']=ops[chosen]
    shapes={**search.LOADS,'672':[(672,672)],'wide':[(1600,400)]}
    with patch.object(search,'LOADS',shapes):
        summary,raw=search.measure(ops,['unroll4','route'],search.lookup_table(),10241220)
    data=dict(arch=arch,choice=chosen,shapes=shapes,seed=10241220,compiler=compiler,
              exact_baseline=ops['route'] is ops['baseline'],summary=summary,raw=raw,
              auto_promote=False)
    search.write_json(folder/'confirm.json',data)
    return data
