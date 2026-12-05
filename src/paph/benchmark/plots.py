"""Offline benchmark figures; differences always retain the sign new minus baseline."""
from __future__ import annotations

from pathlib import Path

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure


def plot_paired(summary: dict, output: Path) -> None:
    """Display the low-service benefit and continuity cost on separate signed axes."""
    overall = [r for r in summary['statistics'] if r['scope'] == 'overall']
    metrics = (('p10_satisfaction', '10th percentile UE satisfaction'), ('critical_loss', 'Critical loss'))
    sets = [[r for r in overall if r['metric'] == metric] for metric, _ in metrics]
    height = max(3.2, 1.9 + 0.33 * max(map(len, sets)))
    fig = Figure(figsize=(12, height), layout='constrained')
    FigureCanvasAgg(fig)
    axes = fig.subplots(1, 2)
    for ax, rows, (_, label) in zip(axes, sets, metrics, strict=True):
        labels = []
        for y, row in enumerate(rows):
            lhs = f"{row['variant']}/{row['policy_id']}"
            rhs = f"{row['baseline_variant']}/{row['baseline_id']}"
            if row['variant'] == row['baseline_variant']:
                pair = f"{row['variant']}: vs {row['baseline_id']}"
            elif row['policy_id'] == row['baseline_id']:
                pair = f"{row['policy_id']}: {row['variant']} − {row['baseline_variant']}"
            else:
                pair = f'{lhs} − {rhs}'
            labels.append(f"{pair}  ({row['n']}/{row['expected_n']})")
            if row['absolute_ci'] is not None:
                ax.hlines(y, *row['absolute_ci'], color='#50808e', linewidth=2)
                ax.plot(row['absolute_diff'], y, 'o', color='#23332e', markersize=4)
            else:
                ax.annotate('undefined', (0, y), xytext=(5, 0), textcoords='offset points', va='center')
        ax.set_yticks(range(len(rows)), labels=labels, fontsize=8)
        ax.invert_yaxis()
        ax.axvline(0, color='0.5', linestyle=':', linewidth=1)
        if not rows:
            ax.text(0.5, 0.5, 'No paired comparisons', transform=ax.transAxes, ha='center')
        ax.set_xlabel(f'{label}: absolute difference (fraction)')
        ax.spines[['top', 'right']].set_visible(False)
        ax.tick_params(axis='x', labelsize=8)
    fig.suptitle(f"{summary['profile']} — {summary['status'].upper()}\n"
                 'Equal-weight scenarios, paired seed bootstrap 95% CI (matched / expected seeds)', fontsize=11)
    fig.savefig(output, dpi=135, metadata={'Software': 'paph'})
