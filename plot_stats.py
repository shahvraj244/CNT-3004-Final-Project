#!/usr/bin/env python3
"""Generates graphs from network_stats.json (the analysis.py collector output).

Usage:
    python plot_stats.py [input_json] [outdir]

Defaults: input 'network_stats.json', outdir '.'.

Produces:
    graph_upload_throughput.png     upload throughput (MB/s) over events
    graph_download_throughput.png   download throughput (MB/s) over events
    graph_transfer_duration.png     upload + download durations (s)
    graph_command_response.png      per-command response times (s)
    graph_client_concurrency.png    active client/session count over time
    graph_summary.png               bar chart of key averages and counts

Uses matplotlib when available; otherwise falls back to pure-stdlib SVG charts.
"""

import os
import sys

from analysis import Collector, summarize

MPL_COLORS = ['#1f77b4', '#d62728', '#2ca02c', '#ff7f0e', '#9467bd', '#17becf']


# ---------- series helpers ----------

def upload_series(events):
    """(event_index, throughput_mb_s) points for uploads with measurable throughput."""
    return [(i, e['throughput_mb_s'])
            for i, e in enumerate(events)
            if e['kind'] == 'upload' and e['throughput_mb_s'] > 0]


def download_series(events):
    return [(i, e['throughput_mb_s'])
            for i, e in enumerate(events)
            if e['kind'] == 'download' and e['throughput_mb_s'] > 0]


def transfer_duration_series(events):
    """(event_index, duration_s) for upload + download events."""
    return [(i, e['duration_s'])
            for i, e in enumerate(events)
            if e['kind'] in ('upload', 'download') and e['duration_s'] > 0]


def command_response_series(events):
    return [(i, e['duration_s']) for i, e in enumerate(events) if e['kind'] == 'command']


def concurrency_series(events):
    return [(i, float(e['concurrency']))
            for i, e in enumerate(events)
            if e['kind'] in ('connect', 'disconnect')]


def summary_bars(events):
    """Key averages/counts as (label, value) pairs for the summary chart."""
    m = summarize(events)
    up, down = m['uploads'], m['downloads']
    return [
        ('avg upload throughput (MB/s)', up['rate_mb_s_avg']),
        ('avg download throughput (MB/s)', down['rate_mb_s_avg']),
        ('max upload throughput (MB/s)', up['rate_mb_s_max']),
        ('max download throughput (MB/s)', down['rate_mb_s_max']),
        ('avg upload duration (s)', up['transfer_time_s']['avg']),
        ('avg download duration (s)', down['transfer_time_s']['avg']),
        ('avg command response (s)', m['commands']['avg']),
        ('uploads', up['count']),
        ('downloads', down['count']),
        ('deletes', m['deletes']),
        ('peak concurrent clients', m['peak_concurrent_clients']),
        ('bytes moved (MB)', m['bytes_moved_mb']),
    ]


# ---------- matplotlib backend ----------

def _mpl_line(path, series_list, title, ylabel, width=1000, height=520):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(width / 120, height / 120))
    for label, data, color in series_list:
        if data:
            xs = [d[0] for d in data]
            ys = [d[1] for d in data]
            ax.plot(xs, ys, marker='o', ms=4, color=color, label=label)
    ax.set_title(title, fontsize=14)
    ax.set_ylabel(ylabel)
    ax.set_xlabel('event index')
    ax.grid(True, alpha=0.3)
    if len(series_list) > 1:
        ax.legend(fontsize=9)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    print(f'  wrote {path}')


def _mpl_bars(path, items, title, width=12, height=5):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(width, height))
    labels = [label for label, _v in items]
    values = [v for _label, v in items]
    ax.bar(range(len(items)), values, color='#4c72b0', edgecolor='black', alpha=0.85)
    ax.set_title(title, fontsize=14)
    ax.set_xticks(range(len(items)))
    ax.set_xticklabels(labels, rotation=20, ha='right', fontsize=8)
    ax.grid(True, axis='y', alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    print(f'  wrote {path}')


def save_line(base, series_list, title, ylabel):
    """Save a line chart as PNG (matplotlib) or SVG (fallback). Returns path."""
    try:
        _mpl_line(base + '.png', series_list, title, ylabel)
        return base + '.png'
    except ImportError:
        _svg_line(base + '.svg', series_list, title, ylabel)
        return base + '.svg'


def save_summary_chart(items, outdir):
    """Save the summary bar chart as PNG (matplotlib) or SVG (fallback)."""
    base = os.path.join(outdir, 'graph_summary')
    try:
        _mpl_bars(base + '.png', items, 'Summary metrics')
        return base + '.png'
    except ImportError:
        _svg_bars(base + '.svg', items)
        return base + '.svg'


# ---------- pure-stdlib SVG fallback backend ----------

def _esc(s):
    return (str(s).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


def _svg_line(path, series_list, title, ylabel, width=900, height=480):
    pad, top, right, bottom = 64, 40, 28, 48
    all_x = [x for _label, data, _c in series_list for x, _y in data]
    all_y = [y for _label, data, _c in series_list for _x, y in data]
    x0, x1 = (min(all_x), max(all_x)) if all_x else (0, 1)
    y0, y1 = (min(all_y), max(all_y)) if all_y else (0, 1)
    if x1 == x0:
        x1 = x0 + 1
    if y1 == y0:
        y1 = y0 + 1e-9

    def sx(x):
        return pad + (x - x0) / (x1 - x0) * (width - pad - right)

    def sy(y):
        return height - bottom - (y - y0) / (y1 - y0) * (height - top - bottom)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{width / 2}" y="22" font-family="sans-serif" font-size="16" '
        f'text-anchor="middle">{_esc(title)}</text>',
        f'<line x1="{pad}" y1="{height - bottom}" x2="{width - right}" '
        f'y2="{height - bottom}" stroke="#333" stroke-width="1"/>',
        f'<line x1="{pad}" y1="{top}" x2="{pad}" y2="{height - bottom}" '
        f'stroke="#333" stroke-width="1"/>',
        f'<text x="16" y="{height / 2}" font-family="sans-serif" font-size="13" '
        f'text-anchor="middle" transform="rotate(-90 16 {height / 2})">{_esc(ylabel)}</text>',
    ]
    for label, data, color in series_list:
        if not data:
            continue
        pts = ' '.join(f'{sx(x):.1f},{sy(y):.1f}' for x, y in data)
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" '
                     f'stroke-width="2" stroke-linejoin="round"/>')
    legend_y = height - 26
    for i, (label, data, color) in enumerate(series_list):
        if not data:
            continue
        tx = pad + 10 + i * 170
        parts.append(f'<text x="{tx}" y="{legend_y}" font-family="sans-serif" '
                     f'font-size="12">{_esc(label)}</text>')
        parts.append(f'<line x1="{tx + 46}" y1="{legend_y - 4}" x2="{tx + 86}" '
                     f'y2="{legend_y - 4}" stroke="{color}" stroke-width="3"/>')
    parts.append('</svg>')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(parts) + '\n')
    print(f'  wrote {path}')


def _svg_bars(path, items, width=1000, height=460):
    pad, left = 64, 30
    vals = [v for _label, v in items]
    maxv = max(vals) if vals else 1
    n = len(items) or 1
    step = (width - 2 * pad - left) / n
    bar_w = min(30, step * 0.6)
    plot_top, plot_h = 40, height - 110
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{width / 2}" y="22" font-family="sans-serif" font-size="16" '
        f'text-anchor="middle">Summary metrics</text>',
        f'<text x="{pad - 6}" y="{plot_top}" font-family="sans-serif" font-size="11" '
        f'text-anchor="end">{maxv:,.3g}</text>',
        f'<line x1="{pad}" y1="{plot_top}" x2="{pad + step * n}" y2="{plot_top}" '
        f'stroke="#333" stroke-width="1"/>',
        f'<line x1="{pad}" y1="{plot_top}" x2="{pad}" y2="{plot_top + plot_h}" '
        f'stroke="#333" stroke-width="1"/>',
    ]
    for i, (label, v) in enumerate(items):
        x = pad + step * i + step * 0.2
        h = max(1.0, v / maxv * plot_h) if v > 0 else 0
        y = plot_top + plot_h - h
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
                     f'height="{h:.1f}" fill="#4c72b0" stroke="black"/>')
        parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{plot_top + plot_h + 16}" '
                     f'font-family="sans-serif" font-size="10" '
                     f'text-anchor="middle">{_esc(label)}</text>')
        parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{y - 4:.1f}" '
                     f'font-family="sans-serif" font-size="9" text-anchor="middle">'
                     f'{v:,.3g}</text>')
    parts.append('</svg>')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(parts) + '\n')
    print(f'  wrote {path}')


# ---------- main ----------

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    src = argv[0] if argv else 'network_stats.json'
    outdir = argv[1] if len(argv) > 1 else '.'
    os.makedirs(outdir, exist_ok=True)
    events = Collector(src).load()
    if not events:
        print(f'No events found in {src}; nothing to graph.')
        return 0
    print(f'Generating graphs from {len(events)} events ({src}):')
    save_line(os.path.join(outdir, 'graph_upload_throughput'),
              [('upload throughput (MB/s)', upload_series(events), MPL_COLORS[0])],
              'Upload throughput', 'MB/s')
    save_line(os.path.join(outdir, 'graph_download_throughput'),
              [('download throughput (MB/s)', download_series(events), MPL_COLORS[1])],
              'Download throughput', 'MB/s')
    save_line(os.path.join(outdir, 'graph_transfer_duration'),
              [('upload+download (s)', transfer_duration_series(events), MPL_COLORS[2])],
              'Transfer duration', 'seconds')
    save_line(os.path.join(outdir, 'graph_command_response'),
              [('command response (s)', command_response_series(events), MPL_COLORS[3])],
              'Command response time', 'seconds')
    save_line(os.path.join(outdir, 'graph_client_concurrency'),
              [('active clients', concurrency_series(events), MPL_COLORS[4])],
              'Client/session concurrency', 'sessions')
    save_summary_chart(summary_bars(events), outdir)
    print('Done.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
