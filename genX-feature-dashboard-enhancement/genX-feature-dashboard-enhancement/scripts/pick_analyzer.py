#!/usr/bin/env python
"""
Diagnose the reset/spike pattern in synthetic indices.

For each symbol, over M5 or H1 bars:
  - Identify "spikes" (bars where |close-open| > k * ATR)
  - Measure: frequency, size distribution, time between spikes
  - Measure: how far price runs after a spike before the next one
"""

import os
import glob
import pandas as pd
import numpy as np
from rich.console import Console
from rich.table import Table
from rich import box

console = Console()

SPIKE_ATR_MULT = 3.0   # a bar is a "spike" if range > 3× ATR(14)

def analyze_symbol(csv_path, symbol):
    df = pd.read_csv(csv_path)
    df.columns = [c.capitalize() for c in df.columns]
    if 'Date' not in df.columns:
        for c in df.columns:
            if c.lower() in ['time', 'datetime']:
                df = df.rename(columns={c: 'Date'})
                break
    df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
    df = df.dropna(subset=['Date', 'Close']).sort_values('Date').reset_index(drop=True)

    if len(df) < 200:
        return None

    high, low, close = df['High'].values, df['Low'].values, df['Close'].values
    tr = np.maximum(high - low,
        np.maximum(np.abs(high - np.roll(close, 1)),
                   np.abs(low - np.roll(close, 1))))
    tr[0] = high[0] - low[0]
    atr = pd.Series(tr).rolling(14).mean().values

    # Spike detection
    bar_range = high - low
    spike_mask = bar_range > (SPIKE_ATR_MULT * atr)
    spike_indices = np.where(spike_mask)[0]

    if len(spike_indices) < 2:
        return None

    # Time between spikes
    gaps = np.diff(spike_indices)
    median_gap = np.median(gaps)
    p10_gap, p90_gap = np.percentile(gaps, [10, 90])

    # Spike size vs ATR
    spike_sizes = bar_range[spike_mask] / atr[spike_mask]
    median_spike_size = np.median(spike_sizes)

    # Direction: down-spike vs up-spike
    down_spikes = ((close[spike_mask] - df['Open'].values[spike_mask]) < 0).sum()
    up_spikes = spike_mask.sum() - down_spikes

    # Post-spike reversion: how much of the spike fills over next 5 bars
    reversion = []
    for i in spike_indices:
        if i + 5 < len(close):
            spike_direction = np.sign(close[i] - df['Open'].values[i])
            next_5 = close[i+1:i+6]
            reversion.append(np.abs(next_5[-1] - close[i]) / np.abs(close[i] - df['Open'].values[i] + 1e-9))
    median_reversion = np.median(reversion) if reversion else np.nan

    return {
        'symbol': symbol,
        'bars': len(df),
        'spikes': int(spike_mask.sum()),
        'spike_pct': round(100 * spike_mask.mean(), 2),
        'median_gap_bars': int(median_gap) if not np.isnan(median_gap) else 0,
        'p10_gap': int(p10_gap) if not np.isnan(p10_gap) else 0,
        'p90_gap': int(p90_gap) if not np.isnan(p90_gap) else 0,
        'median_spike_atr': round(float(median_spike_size), 2),
        'down_spike_pct': round(100 * down_spikes / max(1, spike_mask.sum()), 1),
        'post_spike_reversion': round(float(median_reversion), 2) if not np.isnan(median_reversion) else None,
    }


def main():
    console.print()
    console.rule("[bold cyan]🔬 SYNTHETIC INDEX RESET DIAGNOSTIC[/bold cyan]")

    # Find data files
    csv_files = glob.glob("data/*.csv")
    if not csv_files:
        console.print("[red]No CSVs in data/.[/red]")
        return

    rows = []
    for f in csv_files:
        # Try to parse symbol from filename
        base = os.path.basename(f).replace('.csv', '')
        symbol = base.split('_')[0] if '_' in base else base
        # Get both M1 and M5 if present
        try:
            r = analyze_symbol(f, symbol)
            if r:
                rows.append(r)
        except Exception as e:
            pass

    if not rows:
        console.print("[red]No analyzable files.[/red]")
        return

    df = pd.DataFrame(rows).drop_duplicates(subset=['symbol']).sort_values('symbol')

    t = Table(title="Reset pattern by symbol", box=box.ROUNDED)
    t.add_column("Symbol", style="cyan")
    t.add_column("Bars", justify="right")
    t.add_column("Spikes", justify="right")
    t.add_column("% bars", justify="right")
    t.add_column("Median gap", justify="right")
    t.add_column("P10 gap", justify="right")
    t.add_column("P90 gap", justify="right")
    t.add_column("Size (×ATR)", justify="right")
    t.add_column("% down", justify="right")
    t.add_column("Reversion", justify="right")

    for _, r in df.iterrows():
        t.add_row(
            r['symbol'],
            f"{r['bars']:,}",
            str(r['spikes']),
            f"{r['spike_pct']}%",
            str(r['median_gap_bars']),
            str(r['p10_gap']),
            str(r['p90_gap']),
            f"{r['median_spike_atr']}",
            f"{r['down_spike_pct']}%",
            f"{r['post_spike_reversion']}",
        )
    console.print(t)

    console.print()
    console.print(Panel.fit(
        "[dim]Read: 'Median gap' = average bars between spikes.\n"
        "'Reversion' = fraction of spike that fills in next 5 bars.\n"
        "Symbols with high down-spike % and low median gap are the reset-prone ones.[/dim]",
        border_style="dim",
    ))


if __name__ == "__main__":
    import sys
    main()