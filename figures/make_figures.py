"""Plot the five draft figures from scored counts. Does not rescore."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

OUT = Path(__file__).resolve().parent

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "font.size": 9,
        "axes.labelsize": 9,
        "legend.fontsize": 8,
        "xtick.labelsize": 8,
        "ytick.labelsize": 8,
        "axes.linewidth": 0.6,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
    }
)

AIR = "#0072B2"
DIS = "#E69F00"
CAR = "#D55E00"
BELOW = "#0072B2"
ABOVE = "#D55E00"


def save(fig, name):
    fig.savefig(OUT / f"{name}.pdf", bbox_inches="tight")
    fig.savefig(OUT / f"{name}.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def grouped(ax, labels, series, colors, hatches, width=0.24):
    x = np.arange(len(labels))
    n = len(series)
    offsets = (np.arange(n) - (n - 1) / 2) * width
    for off, (name, values), color, hatch in zip(offsets, series, colors, hatches):
        vals = [np.nan if v is None else v for v in values]
        ax.bar(
            x + off,
            vals,
            width=width * 0.92,
            label=name,
            color=color,
            edgecolor="black",
            linewidth=0.4,
            hatch=hatch,
        )
    ax.set_xticks(x, labels)
    return x, offsets


def fig1():
    fig, ax = plt.subplots(figsize=(7.2, 3.4))
    labels = ["Light", "Typical", "Degraded"]
    series = [
        ("Air, QoS 0", [17.6, 53.3, 147.0]),
        ("Dispenser, QoS 1", [11.5, 32.3, 106.3]),
        ("Cardiac, QoS 2", [22.9, 93.5, 286.6]),
    ]
    grouped(ax, labels, series, [AIR, DIS, CAR], ["///", "\\\\", "xx"])
    ax.set_ylabel("Median one-way delay (ms)")
    ax.set_ylim(0, 320)
    ax.legend(frameon=False, ncol=3, loc="upper left")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    save(fig, "fig1-qos-delay")


def fig2():
    # clients 7-9, [388800, 604800), typical envelopes
    rates = [
        ("Cardiac", [27 / 972088, 29 / 972088, 12831 / 972088]),
        ("Dispenser", [31 / 61200, 31 / 61200, 31 / 61200]),
        ("Air", [5 / 57777, 5 / 57756, 5 / 57765]),
    ]
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    labels = ["Light", "Typical", "Degraded"]
    _, offsets = grouped(ax, labels, rates, [CAR, DIS, AIR], ["xx", "\\\\", "///"])
    ax.set_yscale("log")
    ax.set_ylabel("Flag rate")
    ax.set_ylim(1e-5, 3e-2)
    ax.axhline(1e-4, color="0.35", ls="--", lw=0.7, label=None)
    ax.axhline(1e-3, color="0.35", ls=":", lw=0.7)
    # degraded cardiac is the middle-left of the degraded group: cardiac is first series
    ax.annotate(
        "boundary",
        xy=(2 + offsets[0], 12831 / 972088),
        xytext=(1.15, 0.008),
        fontsize=8,
        arrowprops=dict(arrowstyle="-", color="0.3", lw=0.6),
        ha="right",
        va="center",
    )
    ax.legend(frameon=False, ncol=3, loc="upper left")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    save(fig, "fig2-h2-rates")


def fig3():
    episodes = np.array([1, 2, 3, 4])
    flags = {
        "Cardiac": [27, 10, 0, 0],
        "Dispenser": [31, 14, 8, 4],
        "Air": [5, 0, 0, 0],
    }
    cap = {
        "Cardiac": [8.5, 16.5, 24.5, 32.5],
        "Dispenser": [4.25, 8.25, 12.25, 16.25],
        "Air": [4.25, 8.25, 12.25, 16.25],
    }
    colors = {"Cardiac": CAR, "Dispenser": DIS, "Air": AIR}
    markers = {"Cardiac": "o", "Dispenser": "s", "Air": "^"}
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 3.3))
    for name in ("Cardiac", "Dispenser", "Air"):
        axes[0].plot(
            episodes,
            flags[name],
            color=colors[name],
            marker=markers[name],
            ms=5,
            lw=1.1,
            label=name,
        )
        face = "white" if name == "Air" else colors[name]
        axes[1].plot(
            episodes,
            cap[name],
            color=colors[name],
            marker=markers[name],
            ms=6 if name == "Air" else 5,
            lw=1.1,
            ls="--" if name == "Air" else "-",
            markerfacecolor=face,
            zorder=3 if name == "Air" else 2,
            label=name,
        )
    axes[0].set_ylabel("Legitimate flags")
    axes[1].set_ylabel("Unflagged capacity (per hour)")
    for ax in axes:
        ax.set_xlabel("Alarm episodes in the allowance")
        ax.set_xticks(episodes)
        ax.set_xlim(0.8, 4.2)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
    axes[0].set_ylim(-1, 36)
    axes[1].set_ylim(0, 36)
    axes[0].legend(frameon=False, loc="upper right")
    fig.tight_layout()
    save(fig, "fig3-allowance")


def fig4():
    fig, ax = plt.subplots(figsize=(4.6, 3.4))
    labels = ["Typical", "Degraded"]
    series = [
        ("Gap below", [1, 6707]),
        ("Gap above", [1, 5985]),
    ]
    grouped(ax, labels, series, [BELOW, ABOVE], ["///", "xx"], width=0.32)
    ax.set_yscale("log")
    ax.set_ylabel("Cardiac gap violations")
    ax.set_ylim(0.6, 2e4)
    ax.legend(frameon=False, loc="upper left")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    save(fig, "fig4-gap-boundary")


def fig5():
    fig, ax = plt.subplots(figsize=(7.2, 3.4))
    labels = ["With kick", "No kick", "Offline", "PUBREL held"]
    series = [
        ("Typical", [1, 20, 0, 0]),
        ("Light", [1, None, 0, 0]),
        ("Degraded", [1, None, 0, 0]),
    ]
    x, offsets = grouped(
        ax, labels, series, [AIR, DIS, CAR], ["///", "\\\\", "xx"]
    )
    ax.set_ylabel("Commands delivered after restriction")
    ax.set_ylim(0, 24)
    # counts, including the zeros and the absent no-kick cells
    for i, vals in enumerate([s[1] for s in series]):
        for j, v in enumerate(vals):
            if v is None:
                continue
            ax.text(
                x[j] + offsets[i],
                v + 0.6,
                str(v),
                ha="center",
                va="bottom",
                fontsize=7,
            )
    ax.legend(frameon=False, ncol=3, loc="upper right")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    fig.tight_layout()
    save(fig, "fig5-containment")


if __name__ == "__main__":
    fig1()
    fig2()
    fig3()
    fig4()
    fig5()
    print("wrote", sorted(p.name for p in OUT.glob("fig*.*")))
