"""Plan a route on a prepared window with given gen_* weights, and measure how close it is to the human route.

The cost surface is gpu.field.cost_tensor and the search is generate._least_cost_path (heading-aware), unchanged: a Params copy carries the
weights being tried. Weights may be torch tensors (then the cost surface is differentiable in them, used by inverse RL).
This is the generator's raster route for the 'base' preset; the later steps of generate() (IP optimisation, presets, scoring) are not run here.
"""
from __future__ import annotations
import dataclasses
import math
from pathlib import Path

import numpy as np
import torch
from affine import Affine
from scipy.ndimage import distance_transform_edt

from mca_engine import generate as G
from mca_engine.gpu import field as gfield
from mca_engine.gpu.device import device
from .data import load_window, window_files

# the gen_* weights that shape the cost surface or the path (learned); everything else in Params is fixed
CELL_WEIGHTS = ("gen_slope_weight", "gen_slope_cap", "gen_caution_mult", "gen_water_mult", "gen_tunnel_mult", "gen_valley_viaduct_mult",
                "gen_house_mult", "gen_urban_mult")
PATH_WEIGHTS = ("gen_ip_equiv_m", "gen_turn_rad_equiv_m")
LEARNED = CELL_WEIGHTS + PATH_WEIGHTS
LOWER = {"gen_caution_mult": 1.0, "gen_urban_mult": 1.0, "gen_slope_cap": 1.0}      # multipliers that must not reward the thing they price


def with_weights(p, w: dict):
    return dataclasses.replace(p, **{k: v for k, v in w.items()})


class Task:
    """One prepared window on the device."""

    def __init__(self, npz: Path, dev=None):
        """Layers are kept on `dev` (default: the CPU, so many windows fit) and copied to the compute device while a route is planned."""
        self.meta, A = load_window(npz)
        self.wid, self.route = self.meta["wid"], self.meta["route"]
        self.dev = device()
        import os
        old = os.environ.get("MCA_DEVICE")
        os.environ["MCA_DEVICE"] = str(dev or "cpu")
        self.res = float(self.meta["res"])
        self.tf = Affine(*self.meta["tf"])
        self.tier = self.meta["tier_w"] if self.meta["tier_w"] is not None else float("inf")
        L = {k: A[k] for k in gfield.LAYER_KEYS if k in A}
        L.update(base=self.meta["base"], shape=tuple(self.meta["shape"]))
        try:
            self.T = gfield.layers_to_device(L, A["corridor"])
        finally:
            if old is None:
                os.environ.pop("MCA_DEVICE")
            else:
                os.environ["MCA_DEVICE"] = old
        self.shape = tuple(self.meta["shape"])
        self.human_rc = A["human_rc"]
        hm = np.zeros(self.shape, dtype=bool)
        hm[tuple(self.human_rc.T)] = True
        self.human_edt = distance_transform_edt(~hm) * self.res           # metres from every cell to the human route
        inv = ~self.tf
        rc = lambda xy: tuple(int(v) for v in (inv * tuple(xy))[::-1])
        self.a_rc, self.b_rc = rc(self.meta["a_xy"]), rc(self.meta["b_xy"])
        self.human_len_m = float(np.hypot(*np.diff(A["human_xy"], axis=0).T).sum())

    def device_layers(self) -> dict:
        return {k: (v.to(self.dev, non_blocking=True) if torch.is_tensor(v) else v) for k, v in self.T.items()}

    def cost(self, p, use_tier=True) -> torch.Tensor:
        return gfield.cost_tensor(self.device_layers(), p, tier_w=self.tier if use_tier else None)

    def plan(self, p, use_tier=True, cost=None):
        """Cell path of the generator's base-preset route from A to B (None if cut off)."""
        c = (self.cost(p, use_tier) if cost is None else cost).detach()
        try:
            s, e = G._nearest_free_t(c, self.a_rc), G._nearest_free_t(c, self.b_rc)
        except ValueError:
            return None
        pf = dataclasses.replace(p, gen_ip_equiv_m=float(p.gen_ip_equiv_m), gen_turn_rad_equiv_m=float(p.gen_turn_rad_equiv_m))
        _, path = G._least_cost_path(c, s, e, pf, self.res)
        del c
        return None if path is None else np.asarray(path, dtype=np.int64)

    def compare(self, path) -> dict:
        """Closeness of a planned cell path to the human route (metres)."""
        if path is None:
            return {"mean_m": 1e5, "to_human_m": 1e5, "from_human_m": 1e5, "hausdorff_m": 1e5, "within_250m": 0.0, "length_ratio": float("nan")}
        d_ph = self.human_edt[tuple(path.T)]
        pm = np.zeros(self.shape, dtype=bool)
        pm[tuple(path.T)] = True
        d_hp = (distance_transform_edt(~pm) * self.res)[tuple(self.human_rc.T)]
        step = np.hypot(*np.diff(path, axis=0).T).sum() * self.res
        return {"mean_m": float(0.5 * (d_ph.mean() + d_hp.mean())), "to_human_m": float(d_ph.mean()), "from_human_m": float(d_hp.mean()),
                "hausdorff_m": float(max(d_ph.max(), d_hp.max())), "within_250m": float((d_hp <= 250.0).mean()),
                "length_ratio": float(step / self.human_len_m)}

    @staticmethod
    def path_cost(c: torch.Tensor, path: np.ndarray) -> torch.Tensor:
        """Cost of a cell path on surface c as the solver counts it (mean of the two cells x step length, in cells). Impassable cells are
        left out (the human route may cross ground the generator forbids)."""
        idx = torch.as_tensor(path, device=c.device)
        v = c[idx[:, 0], idx[:, 1]]
        step = torch.linalg.norm(torch.diff(idx.to(torch.float32), dim=0), dim=1)
        e = 0.5 * (v[1:] + v[:-1]) * step
        return torch.where(torch.isfinite(e), e, torch.zeros_like(e)).sum()


def load_tasks(win_dir: Path, routes=None, dev=None) -> list[Task]:
    out = []
    for f in window_files(win_dir):
        if routes and f.stem.split("_")[0] not in routes:
            continue
        out.append(Task(f, dev))
    return out
