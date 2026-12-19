"""Read an existing archive in the primary checkout under its own shared lock."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
import subprocess

import loop


@contextmanager
def primary_archive():
    common = subprocess.check_output(['git', 'rev-parse', '--git-common-dir'],
                                     cwd=loop.ROOT, text=True).strip()
    root = (loop.ROOT/common).resolve().parent
    loop.check(root != loop.ROOT and (root/'.git').is_dir(),
               '需要同仓库的独立工作树，在主工作区请直接运行 replay')
    loop.check(not (root/'PAUSE').exists(), '主工作区已暂停')
    # Do not create a missing lock, start a cycle, or write into the source tree.
    with (root/'runs/.lock').open('rb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('主工作区正在采集，暂不复算') from None
        loop.check(not (root/'PAUSE').exists(), '主工作区已暂停')
        loop.check((root/'archive/1216-omni/manifest.json').is_file(), '主工作区缺少历史档案')
        yield root
