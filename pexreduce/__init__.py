# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
from ._about import __version__, __author__, __copyright__, __license__, __url__  # noqa: F401

# One BLAS thread, always: np.linalg.solve (receiver trees in reduce/netblock.py) gives last-bit differences with
# the number of OpenBLAS threads, and the tree merges compare nearly equal R values, so the reduced netlist would
# depend on the machine's core count. One thread: the same netlist everywhere (and faster on these small systems;
# the stream engine runs its own processes instead). Before numpy loads: the environment; after: the library call.
import os as _os
for _v in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
    _os.environ[_v] = '1'


def _blas_one_thread() -> None:
    import sys
    if 'numpy' not in sys.modules:
        return                                            # the environment above applies when it loads
    import ctypes
    try:
        with open('/proc/self/maps') as f:
            libs = {x for x in (ln.split()[-1] for ln in f) if 'blas' in x.lower() and '.so' in x}
    except OSError:
        return
    for p in libs:
        try:
            lib = ctypes.CDLL(p)
        except OSError:
            continue
        for fn in ('openblas_set_num_threads64_', 'openblas_set_num_threads', 'scipy_openblas_set_num_threads64_',
                   'scipy_openblas_set_num_threads', 'MKL_Set_Num_Threads'):
            f_ = getattr(lib, fn, None)
            if f_ is not None:
                f_(1)


_blas_one_thread()
