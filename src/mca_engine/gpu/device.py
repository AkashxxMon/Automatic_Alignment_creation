"""Device choice: the GPU when torch sees one (MCA_DEVICE=cpu forces the CPU, used by tests)."""
from __future__ import annotations
import os

os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")      # before CUDA starts: less fragmentation on big grids
import torch


def device() -> torch.device:
    want = os.environ.get("MCA_DEVICE", "").lower()
    if want:
        return torch.device(want)
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


BYTES_PER_CELL = 560.0       # peak per grid cell: cost layers plus the heading-aware solver (8 headings in float64)


RAM_BYTES_PER_CELL = 800.0   # host memory per cell while a corridor is prepared (about 25 layers, their temporaries, the distance transforms)
RAM_SHARE = 0.45             # of the memory available right now (other programs keep theirs)


def ram_available_gb() -> float:
    """Memory the operating system says is available to this process, in GB (inf if it cannot be read)."""
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1e6
    except OSError:
        pass
    return float("inf")


def cell_budget(want_cells: float) -> float:
    """The most cells a grid may have: what was asked for, but no more than ~70% of the free device memory holds, and no more than the
    host memory available right now allows for preparing it."""
    dev = device()
    ram_cells = RAM_SHARE * ram_available_gb() * 1e9 / RAM_BYTES_PER_CELL
    if dev.type != "cuda":
        return min(want_cells, 20e6, ram_cells)
    free, _ = torch.cuda.mem_get_info(dev)
    return float(min(want_cells, 0.7 * free / BYTES_PER_CELL, ram_cells))
