#!/usr/bin/env python3
"""Plot results.csv from benchmark.py. Run after collecting simulator results."""

import argparse
import csv
import json
import math
from pathlib import Path
import sys

import benchmark as bench

ROOT = Path(__file__).resolve().parent
VARIANT_LABELS = {
    'column_sw': 'Column / software add', 'row_sw': 'Row / software add',
    'column_hw': 'Column / hardware add', 'row_hw': 'Row / hardware add',
}
CACHE_LABELS = {
    'baseline': 'Baseline: 1 KiB (64 x 16 B)',
    'block_x4': 'Larger blocks: 4 KiB (64 x 64 B)',
    'blocks_x4': 'More blocks: 4 KiB (256 x 16 B)',
    'both_x2': 'Mixed increase: 4 KiB (128 x 32 B)',
}
COLORS = ['#0072B2', '#D55E00', '#009E73', '#CC79A7']


def load_results(path):
    """Use only verified rows, rejecting duplicate or invalid measurements."""
    rows, seen = [], set()
    required = {'size', 'cache', 'variant', 'cycles', 'd_miss_rate', 'verified'}
    with path.open(newline='', encoding='utf-8-sig') as stream:
        reader = csv.DictReader(stream)
        if not required.issubset(reader.fieldnames or []):
            raise ValueError('results.csv is missing columns: ' +
                             ', '.join(sorted(required - set(reader.fieldnames or []))))
        for line, raw in enumerate(reader, 2):
            try:
                row = dict(raw, size=int(raw['size']), cycles=int(raw['cycles']),
                           d_miss_rate=float(raw['d_miss_rate']))
                if raw['verified'].strip().lower() != 'true':
                    raise ValueError('measurement has not been verified')
                if row['size'] <= 0 or row['cycles'] <= 0:
                    raise ValueError('size and cycles must be positive')
                if row['variant'] not in bench.VARIANTS or row['cache'] not in CACHE_LABELS:
                    raise ValueError('unknown variant or cache name')
                if not math.isfinite(row['d_miss_rate']) or not 0 <= row['d_miss_rate'] <= 1:
                    raise ValueError('d_miss_rate must be a fraction in [0, 1]')
                key = row['size'], row['cache'], row['variant']
                if key in seen:
                    raise ValueError(f'duplicate configuration: {key}')
                seen.add(key)
                rows.append(row)
            except (ValueError, TypeError, AttributeError) as exc:
                raise ValueError(f'{path}, line {line}: {exc}') from exc
    if not rows:
        raise ValueError('No measurements found. Run benchmark.py without --prepare-only first.')
    return rows


def draw_graphs(rows, output, formats, incomplete=False):
    # Agg writes images without opening windows, including on headless machines.
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter, ScalarFormatter

    plt.rcParams.update({'font.size': 10, 'axes.titlesize': 11,
                         'axes.spines.top': False, 'axes.spines.right': False})
    sizes = sorted({row['size'] for row in rows})
    # Reuse the benchmark's comparison formulas so speedup direction stays identical.
    speedups = bench.comparisons(rows)
    output.mkdir(parents=True, exist_ok=True)
    written = []
    status = 'PARTIAL RESULTS. ' if incomplete else ''

    def line(ax, values, label, color, style='-'):
        # NaN leaves visible gaps rather than joining missing size/configuration pairs.
        y = [values.get(n, math.nan) for n in sizes]
        if any(math.isfinite(v) for v in y):
            ax.plot(sizes, y, marker='o', markersize=4, linewidth=1.8,
                    label=label, color=color, linestyle=style)

    def finish(fig, axes, name, title, ylabel, ratio=False, percent=False):
        fig.suptitle(title, fontsize=16, fontweight='bold')
        for ax in axes:
            has_data = bool(ax.lines)
            if ratio:
                ax.axhline(1, color='#777777', linewidth=1, linestyle=':', zorder=0)
            ax.set_xscale('log', base=2)
            ax.set_xticks(sizes)
            ax.xaxis.set_major_formatter(ScalarFormatter())
            ax.set_xlabel('Square matrix dimension N (N x N)')
            ax.set_ylabel(ylabel)
            ax.grid(True, alpha=.22)
            if percent:
                ax.yaxis.set_major_formatter(PercentFormatter(xmax=1))
                ax.set_ylim(0, 1)
            if has_data:
                ax.legend(fontsize=8, loc='best')
                if ratio:
                    ax.set_ylim(bottom=0)
            else:
                ax.text(.5, .5, 'No paired measurements' if ratio else 'No measurements',
                        transform=ax.transAxes, ha='center', color='#666666')
        footnote = ('Speedup = baseline / candidate. Above 1 favors the candidate.' if ratio else
                    'Cycles use the benchmark\'s serial-stall estimate: core + I-cache stalls + D-cache stalls.'
                    if not percent else 'Miss rate = data-cache misses / (hits + misses).')
        fig.text(.02, .015, status + footnote, fontsize=9, color='#555555')
        fig.tight_layout(rect=(0, .045, 1, .94))
        for extension in formats:
            path = output / f'{name}.{extension}'
            fig.savefig(path, dpi=200, bbox_inches='tight')
            written.append(path)
        plt.close(fig)

    # One panel per cache: four versions share the same log cycle scale.
    fig, grid = plt.subplots(2, 2, figsize=(12, 8), sharey=True)
    axes = list(grid.flat)
    for ax, cache in zip(axes, CACHE_LABELS):
        ax.set_title(CACHE_LABELS[cache])
        ax.set_yscale('log')
        for variant, color in zip(VARIANT_LABELS, COLORS):
            points = {r['size']: r['cycles'] for r in rows
                      if r['cache'] == cache and r['variant'] == variant}
            line(ax, points, VARIANT_LABELS[variant], color)
    finish(fig, axes, 'cycles', 'Execution cost by implementation and cache',
           'Estimated total cycles (log scale)')

    # These are the two traversal/arithmetic comparisons requested in Part 3.
    for kind, name, title in [
        ('row_vs_column', 'traversal_speedup', 'Row-first traversal versus column-first'),
        ('hardware_vs_software', 'addition_speedup', 'Hardware addition versus software addition'),
    ]:
        fig, grid = plt.subplots(2, 2, figsize=(12, 8), sharey=True)
        axes = list(grid.flat)
        for ax, cache in zip(axes, CACHE_LABELS):
            ax.set_title(CACHE_LABELS[cache])
            candidates = (('row_sw', 'Software addition'), ('row_hw', 'Hardware addition')) \
                if kind == 'row_vs_column' else (('column_hw', 'Column traversal'), ('row_hw', 'Row traversal'))
            for (candidate, label), color in zip(candidates, COLORS):
                points = {r['size']: r['speedup'] for r in speedups
                          if r['comparison'] == kind and r['candidate_cache'] == cache
                          and r['candidate_variant'] == candidate}
                line(ax, points, label, color)
        finish(fig, axes, name, title, 'Speedup (times)', ratio=True)

    # Holding the implementation fixed isolates the benefit of each cache geometry.
    fig, grid = plt.subplots(2, 2, figsize=(12, 8), sharey=True)
    axes = list(grid.flat)
    for ax, variant in zip(axes, VARIANT_LABELS):
        ax.set_title(VARIANT_LABELS[variant])
        for cache, color in zip(list(CACHE_LABELS)[1:], COLORS):
            points = {r['size']: r['speedup'] for r in speedups
                      if r['comparison'] == 'larger_cache_vs_baseline'
                      and r['candidate_variant'] == variant and r['candidate_cache'] == cache}
            line(ax, points, CACHE_LABELS[cache], color)
    finish(fig, axes, 'cache_speedup', 'Each 4 KiB data cache versus the 1 KiB baseline',
           'Speedup (times)', ratio=True)

    # Both upgrades use the SAME software/1-KiB baseline in each panel.
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.8), sharey=True)
    for ax, order in zip(axes, ('column', 'row')):
        ax.set_title(order.capitalize() + ' traversal')
        points = {r['size']: r['speedup'] for r in speedups
                  if r['comparison'] == 'hardware_vs_software'
                  and r['candidate_cache'] == 'baseline' and r['candidate_variant'] == order + '_hw'}
        line(ax, points, 'Hardware add + 1 KiB cache', COLORS[0])
        for cache, color in zip(list(CACHE_LABELS)[1:], COLORS[1:]):
            points = {r['size']: r['speedup'] for r in speedups
                      if r['comparison'] == 'larger_cache_vs_baseline'
                      and r['candidate_variant'] == order + '_sw' and r['candidate_cache'] == cache}
            line(ax, points, 'Software add / ' + CACHE_LABELS[cache], color)
    finish(fig, list(axes), 'upgrade_comparison', 'Upgrade speedup relative to software addition with 1 KiB',
           'Speedup (times)', ratio=True)

    fig, grid = plt.subplots(2, 2, figsize=(12, 8), sharey=True)
    axes = list(grid.flat)
    for ax, cache in zip(axes, CACHE_LABELS):
        ax.set_title(CACHE_LABELS[cache])
        for variant, color in zip(VARIANT_LABELS, COLORS):
            points = {r['size']: r['d_miss_rate'] for r in rows
                      if r['cache'] == cache and r['variant'] == variant}
            line(ax, points, VARIANT_LABELS[variant], color)
    finish(fig, axes, 'data_cache_miss_rate', 'Data-cache miss rates by implementation',
           'Data-cache miss rate', percent=True)
    return written


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results_dir', type=Path, nargs='?', default=ROOT / 'benchmark-results',
                        help='folder containing results.csv (default: benchmark-results beside this script)')
    parser.add_argument('--output', type=Path, help='graph folder (default: RESULTS_DIR/graphs)')
    parser.add_argument('--formats', nargs='+', choices=('png', 'pdf', 'svg'), default=['png', 'pdf'])
    args = parser.parse_args(argv)
    try:
        rows = load_results(args.results_dir / 'results.csv')
        sizes = {row['size'] for row in rows}
        manifest_path = args.results_dir / 'manifest.json'
        status = None
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            sizes.update(manifest.get('settings', {}).get('sizes', []))
            status = manifest.get('status')
        expected = len(sizes) * len(bench.VARIANTS) * len(bench.CACHES)
        incomplete = len(rows) != expected or status not in (None, 'complete')
        if incomplete:
            print(f'Warning: partial experiment ({len(rows)}/{expected} configurations; '
                  f'manifest status: {status or "unavailable"}). Graphs will be labeled partial.', file=sys.stderr)
        written = draw_graphs(rows, args.output or args.results_dir / 'graphs',
                              list(dict.fromkeys(args.formats)), incomplete)
        print(f'Plotted {len(rows)} verified configurations:')
        for path in written:
            print(f'  {path}')
        return 0
    except ImportError:
        print('Matplotlib is required. Install it with: python -m pip install matplotlib', file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f'Plotting failed: {exc}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
