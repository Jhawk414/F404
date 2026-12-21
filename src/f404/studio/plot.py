"""Optional lazy-imported matplotlib plotting helpers for ``f404.studio``."""
from pathlib import Path

import numpy as np


def _require_matplotlib():
    try:
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise ImportError(
            "matplotlib is an optional dependency; install it with "
            '`pip install "f404[plot]"` or `uv sync --extra plot`.'
        ) from exc
    return plt


def plot(deck, x, y, *, by=None, ax=None, save_path=None,
         title=None, xlabel=None, ylabel=None):
    """Line plot of ``y`` vs ``x`` over converged rows of ``deck``.

    When creating a figure internally, callers running batch plots should call
    ``plt.close(ax.figure)`` when done.
    """
    plt = _require_matplotlib()
    conv = deck.converged()
    if ax is None:
        _, ax = plt.subplots(figsize=(7, 4.5))

    x_vals = np.asarray(conv[x], dtype=np.float64)
    y_vals = np.asarray(conv[y], dtype=np.float64)
    if by is None:
        order = np.argsort(x_vals)
        ax.plot(x_vals[order], y_vals[order], marker='o')
    else:
        groups = conv[by]
        labels = list(dict.fromkeys(groups))
        for label in labels:
            mask = np.array([g == label for g in groups], dtype=bool)
            gx, gy = x_vals[mask], y_vals[mask]
            order = np.argsort(gx)
            ax.plot(gx[order], gy[order], marker='o', label=str(label))
        ax.legend()

    ax.set_xlabel(xlabel or x)
    ax.set_ylabel(ylabel or y)
    if title:
        ax.set_title(title)
    ax.grid(True, alpha=0.3)

    if save_path is not None:
        path = Path(save_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        ax.figure.savefig(path, dpi=150, bbox_inches='tight')
    return ax


def carpet_plot(deck, x_var, y_var, z_metric, *, point='DESIGN', ax=None,
                save_path=None, title=None, xlabel=None, ylabel=None, zlabel=None):
    """Filled contour plot of ``z_metric`` over a 2D grid of ``(x_var, y_var)``.

    When creating a figure internally, callers running batch plots should call
    ``plt.close(ax.figure)`` when done.
    """
    plt = _require_matplotlib()
    conv = deck.converged()
    if point is not None and 'point' in conv:
        mask = np.array([p == point for p in conv['point']], dtype=bool)
        conv = conv[mask]

    x_vals = np.asarray(conv[x_var], dtype=np.float64)
    y_vals = np.asarray(conv[y_var], dtype=np.float64)
    z_vals = np.asarray(conv[z_metric], dtype=np.float64)
    finite = np.isfinite(x_vals) & np.isfinite(y_vals) & np.isfinite(z_vals)
    x_vals, y_vals, z_vals = x_vals[finite], y_vals[finite], z_vals[finite]
    if len(x_vals) < 3:
        raise ValueError(
            f"carpet_plot needs at least 3 converged finite points, got {len(x_vals)}"
        )

    if ax is None:
        _, ax = plt.subplots(figsize=(7, 5))

    cf = ax.tricontourf(x_vals, y_vals, z_vals, levels=12, cmap='viridis')
    cs = ax.tricontour(x_vals, y_vals, z_vals, levels=8, colors='k', linewidths=0.6)
    ax.clabel(cs, inline=True, fontsize=8, fmt='%.3g')
    ax.scatter(x_vals, y_vals, c='white', edgecolors='k', s=28, zorder=4)
    cbar = ax.figure.colorbar(cf, ax=ax)
    cbar.set_label(zlabel or z_metric)

    ax.set_xlabel(xlabel or x_var)
    ax.set_ylabel(ylabel or y_var)
    ax.set_title(title or f"{z_metric} ({point})")
    ax.grid(True, alpha=0.25)

    if save_path is not None:
        path = Path(save_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        ax.figure.savefig(path, dpi=150, bbox_inches='tight')
    return ax
