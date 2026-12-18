"""
Advanced TUI dashboard for the GenX audit tool.
Multi-panel, live-updating, with sparklines, bar charts, heatmaps,
and interactive navigation.
"""

import time
from collections import deque
from datetime import datetime

from rich.console import Console, Group
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich.live import Live
from rich import box

import plotext as plt


class AuditTUI:
    """Live terminal dashboard for audit results."""

    PAGES = [
        ("📊", "Overview"),
        ("📈", "PnL & Equity"),
        ("🎯", "Optimization"),
        ("🛰️", "Live Sessions"),
        ("🧠", "ML Models"),
        ("⚠️", "Issues"),
    ]

    def __init__(self, results, config, refresh_interval=2):
        self.results = results
        self.config = config
        self.refresh_interval = refresh_interval
        self.current_page = 0
        self._stop = False
        self._last_refresh = datetime.now()
        self._frame = 0

    # ------------------------------------------------------------------
    # NAVIGATION
    # ------------------------------------------------------------------
    def next_page(self):
        self.current_page = (self.current_page + 1) % len(self.PAGES)

    def prev_page(self):
        self.current_page = (self.current_page - 1) % len(self.PAGES)

    def jump_to(self, index):
        if 0 <= index < len(self.PAGES):
            self.current_page = index

    # ------------------------------------------------------------------
    # DATA HELPERS
    # ------------------------------------------------------------------
    def _check_by_name(self, name):
        for r in self.results:
            if r['name'].lower() == name.lower():
                return r
        return None

    def _all_stats(self):
        stats = {}
        for r in self.results:
            stats.update(r['stats'])
        return stats

    def _all_issues(self):
        issues = []
        for r in self.results:
            for sev, msg in r['issues']:
                issues.append((r['name'], sev, msg))
        return issues

    def _severity_counts(self):
        critical = sum(1 for r in self.results for s, _ in r['issues'] if s == 'critical')
        warning = sum(1 for r in self.results for s, _ in r['issues'] if s == 'warning')
        info = sum(1 for r in self.results for s, _ in r['issues'] if s == 'info')
        return critical, warning, info

    # ------------------------------------------------------------------
    # PANELS
    # ------------------------------------------------------------------
    def _header(self):
        self._frame += 1
        spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[self._frame % 10]
        title = Text(f"{spinner}  🛡️  GENX AUDIT DASHBOARD", style="bold cyan")
        subtitle = Text(
            f"Page {self.current_page + 1}/{len(self.PAGES)}: "
            f"{self.PAGES[self.current_page][1]}    "
            f"Updated: {self._last_refresh.strftime('%H:%M:%S')}",
            style="dim"
        )
        return Panel(
            Align.center(Group(title, subtitle)),
            box=box.DOUBLE, border_style="cyan", height=4,
        )

    def _nav(self):
        items = []
        for i, (icon, name) in enumerate(self.PAGES):
            if i == self.current_page:
                items.append(f"[bold cyan]▶ {icon} {name}[/bold cyan]")
            else:
                items.append(f"[dim]  {icon} {name}[/dim]")
        text = "  ".join(items)
        return Panel(Align.center(Text.from_markup(text)),
                     box=box.SIMPLE, border_style="dim", height=3)

    # ------------------------------------------------------------------
    # PAGE: OVERVIEW
    # ------------------------------------------------------------------
    def _page_overview(self):
        stats = self._all_stats()
        critical, warning, info = self._severity_counts()

        # Score card
        total_issues = critical + warning + info
        health = 100 - (critical * 20 + warning * 5 + info * 1)
        health = max(0, min(100, health))
        if health >= 85:
            health_style = "green"
            health_label = "HEALTHY"
        elif health >= 60:
            health_style = "yellow"
            health_label = "ATTENTION"
        else:
            health_style = "red"
            health_label = "CRITICAL"

        card = Table(box=box.DOUBLE, border_style=health_style, show_header=False)
        card.add_column("Metric", style="cyan")
        card.add_column("Value", justify="right", style=health_style)
        card.add_row("Overall Health", f"{health:.0f}% {health_label}")
        card.add_row("Checks Run", str(len(self.results)))
        card.add_row("Critical Issues", str(critical))
        card.add_row("Warnings", str(warning))
        card.add_row("Info", str(info))

        # Data coverage
        coverage = Table(title="📦 Data Coverage", box=box.ROUNDED)
        coverage.add_column("Dataset", style="cyan")
        coverage.add_column("Count", justify="right", style="green")
        keys = [
            ('research_db_records', 'Research DB records'),
            ('backtest_summaries', 'Backtest summaries'),
            ('optimized_combinations', 'Optimizations'),
            ('dna_profiles', 'DNA profiles'),
            ('live_sessions', 'Live sessions'),
            ('ml_models', 'ML models'),
        ]
        for key, label in keys:
            coverage.add_row(label, f"{stats.get(key, 0):,}")

        # Issue severity bar
        total = max(1, critical + warning + info)
        bar_width = 40
        cw = int(bar_width * critical / total)
        ww = int(bar_width * warning / total)
        iw = bar_width - cw - ww
        bar = Text()
        if cw:
            bar.append("█" * cw, style="red")
        if ww:
            bar.append("█" * ww, style="yellow")
        if iw:
            bar.append("█" * iw, style="blue")

        bar_panel = Panel(
            Group(
                Align.center(Text("Issue Severity Distribution", style="bold")),
                Align.center(bar),
                Align.center(Text(
                    f"[red]██ Critical ({critical})[/red]  "
                    f"[yellow]██ Warning ({warning})[/yellow]  "
                    f"[blue]██ Info ({info})[/blue]"
                )),
            ),
            box=box.ROUNDED, border_style="dim",
        )

        # Layout
        layout = Layout()
        layout.split_row(
            Layout(Panel(card, title="🩺 Health", border_style=health_style), ratio=1),
            Layout(Panel(coverage, border_style="green"), ratio=1),
            Layout(bar_panel, ratio=1),
        )
        return layout

    # ------------------------------------------------------------------
    # PAGE: PnL & EQUITY
    # ------------------------------------------------------------------
    def _page_pnl(self):
        stats = self._all_stats()
        total_pnl = stats.get('total_pnl', 0)
        avg_pnl = stats.get('avg_pnl', 0)
        std_pnl = stats.get('std_pnl', 0)
        win_rate = stats.get('win_rate', 0)
        pf = stats.get('profit_factor', 0)
        max_dd = stats.get('max_drawdown_pct', 0)
        sharpe = stats.get('sharpe_like', 0)

        # KPI cards
        kpi = Table(box=box.ROUNDED, show_header=False)
        kpi.add_column("Metric", style="cyan")
        kpi.add_column("Value", justify="right")
        kpi.add_row("Total PnL", f"[{'green' if total_pnl >= 0 else 'red'}]${total_pnl:,.2f}[/]")
        kpi.add_row("Avg PnL", f"${avg_pnl:.2f}")
        kpi.add_row("Std PnL", f"${std_pnl:.2f}")
        kpi.add_row("Win Rate", f"{win_rate:.1f}%")
        kpi.add_row("Profit Factor", f"{pf:.2f}")
        kpi.add_row("Max Drawdown", f"[red]{max_dd:.1f}%[/red]")
        kpi.add_row("Sharpe-like", f"{sharpe:.2f}")

        # Sparkline of cumulative PnL (mock from db if not available)
        db_pnl = None
        for r in self.results:
            if 'PnL' in r['name'] or 'Trade Consistency' in r['name']:
                pass
        # Use loader data if we can grab it
        spark_text = self._pnl_sparkline()

        # Bar chart of top symbols by PnL
        sym_chart = self._symbols_bar_chart()

        layout = Layout()
        layout.split_row(
            Layout(Panel(kpi, title="💰 PnL Metrics", border_style="green"), ratio=1),
            Layout(Panel(spark_text, title="📈 Equity Sparkline",
                         border_style="cyan"), ratio=1),
            Layout(Panel(sym_chart, title="🏆 Top Symbols",
                         border_style="yellow"), ratio=2),
        )
        return layout

    def _pnl_sparkline(self):
        # Try to find data in results (loader not passed, so we use placeholders)
        # In a real integration, the loader would be stored on the TUI.
        values = []
        for r in self.results:
            if 'total_pnl' in r['stats']:
                values.append(r['stats']['total_pnl'])
        if not values:
            return Align.center(Text("No PnL data", style="dim"))

        blocks = "▁▂▃▄▅▆▇█"
        mn, mx = min(values), max(values)
        if mx == mn:
            spark = "─" * len(values)
        else:
            spark = "".join(blocks[int((v - mn) / (mx - mn) * (len(blocks) - 1))]
                            for v in values)
        return Align.center(Text(spark, style="green"))

    def _symbols_bar_chart(self):
        # Placeholder; real data would come from the loader
        return Align.center(Text("(no symbol breakdown available)", style="dim"))

    # ------------------------------------------------------------------
    # PAGE: OPTIMIZATION
    # ------------------------------------------------------------------
    def _page_optimization(self):
        opt = self._check_by_name("Optimization Audit")
        if not opt:
            return Panel(Text("No optimization data", style="dim"),
                         border_style="dim")

        stats = opt['stats']
        table = Table(box=box.ROUNDED, show_header=False)
        table.add_column("Metric", style="cyan")
        table.add_column("Value", justify="right", style="green")
        for k, v in stats.items():
            table.add_row(k.replace('_', ' ').title(), str(v))

        # Convergence bar
        converged = stats.get('ga_converged', 0)
        not_conv = stats.get('ga_not_converged', 0)
        total = max(1, converged + not_conv)
        width = 40
        cw = int(width * converged / total)
        bar = Text()
        bar.append("█" * cw, style="green")
        bar.append("░" * (width - cw), style="red")

        conv_panel = Panel(
            Group(
                Align.center(Text("GA Convergence", style="bold")),
                Align.center(bar),
                Align.center(Text(
                    f"[green]Converged: {converged}[/green]  "
                    f"[red]Not: {not_conv}[/red]"
                )),
            ),
            box=box.ROUNDED, border_style="yellow",
        )

        layout = Layout()
        layout.split_row(
            Layout(Panel(table, title="🎯 Optimization Stats",
                         border_style="green"), ratio=2),
            Layout(conv_panel, ratio=1),
        )
        return layout

    # ------------------------------------------------------------------
    # PAGE: LIVE SESSIONS
    # ------------------------------------------------------------------
    def _page_live(self):
        live = self._check_by_name("Live Session Audit")
        if not live:
            return Panel(Text("No live data", style="dim"), border_style="dim")

        stats = live['stats']
        table = Table(box=box.ROUNDED, show_header=False)
        table.add_column("Metric", style="cyan")
        table.add_column("Value", justify="right", style="green")
        for k, v in stats.items():
            table.add_row(k.replace('_', ' ').title(), str(v))

        # Stale ratio meter
        stale = stats.get('stale_ratio', 0)
        width = 40
        filled = int(width * min(1.0, stale / 0.5))
        bar = Text()
        bar.append("█" * filled, style="red" if stale > 0.2 else "yellow")
        bar.append("░" * (width - filled), style="dim")

        stale_panel = Panel(
            Group(
                Align.center(Text("Stale Trade Ratio", style="bold")),
                Align.center(bar),
                Align.center(Text(f"{stale * 100:.1f}%", style="bold")),
            ),
            box=box.ROUNDED, border_style="red" if stale > 0.2 else "yellow",
        )

        layout = Layout()
        layout.split_row(
            Layout(Panel(table, title="🛰️ Live Stats", border_style="green"), ratio=2),
            Layout(stale_panel, ratio=1),
        )
        return layout

    # ------------------------------------------------------------------
    # PAGE: ML MODELS
    # ------------------------------------------------------------------
    def _page_ml(self):
        ml = self._check_by_name("ML Model Audit")
        if not ml:
            return Panel(Text("No ML data", style="dim"), border_style="dim")

        stats = ml['stats']
        table = Table(box=box.ROUNDED, show_header=False)
        table.add_column("Metric", style="cyan")
        table.add_column("Value", justify="right", style="green")
        for k, v in stats.items():
            if isinstance(v, float):
                table.add_row(k.replace('_', ' ').title(), f"{v:.3f}")
            else:
                table.add_row(k.replace('_', ' ').title(), str(v))

        # Accuracy gauge
        avg_acc = stats.get('avg_accuracy', 0)
        best_acc = stats.get('best_accuracy', 0)
        width = 30
        filled = int(width * avg_acc)
        bar = Text()
        bar.append("█" * filled, style="green" if avg_acc > 0.6 else "yellow")
        bar.append("░" * (width - filled), style="dim")

        gauge = Panel(
            Group(
                Align.center(Text("Average Accuracy", style="bold")),
                Align.center(bar),
                Align.center(Text(f"{avg_acc:.3f}", style="bold")),
                Text(""),
                Align.center(Text(f"Best: {best_acc:.3f}", style="green")),
            ),
            box=box.ROUNDED, border_style="cyan",
        )

        layout = Layout()
        layout.split_row(
            Layout(Panel(table, title="🧠 ML Stats", border_style="green"), ratio=2),
            Layout(gauge, ratio=1),
        )
        return layout

    # ------------------------------------------------------------------
    # PAGE: ISSUES
    # ------------------------------------------------------------------
    def _page_issues(self):
        issues = self._all_issues()
        if not issues:
            return Panel(
                Align.center(Text("✅ No issues detected", style="bold green")),
                border_style="green", box=box.DOUBLE,
            )

        table = Table(box=box.ROUNDED)
        table.add_column("Check", style="cyan", no_wrap=True)
        table.add_column("Severity", no_wrap=True)
        table.add_column("Message", style="white")

        for check, sev, msg in issues:
            if sev == 'critical':
                sev_txt = "[red]CRIT[/red]"
            elif sev == 'warning':
                sev_txt = "[yellow]WARN[/yellow]"
            else:
                sev_txt = "[dim]INFO[/dim]"
            table.add_row(check[:22], sev_txt, msg)

        return Panel(table, title="⚠️ All Issues", border_style="red")

    # ------------------------------------------------------------------
    # FOOTER
    # ------------------------------------------------------------------
    def _footer(self):
        return Panel(
            Align.center(Text(
                "Controls: [n]ext  [p]rev  [q]uit    |    "
                "Auto-refresh every 2s    |    Powered by Rich + Plotext",
                style="dim"
            )),
            box=box.SIMPLE, border_style="dim", height=3,
        )

    # ------------------------------------------------------------------
    # RENDER
    # ------------------------------------------------------------------
    def render(self):
        layout = Layout()
        layout.split(
            Layout(name="header", size=4),
            Layout(name="nav", size=3),
            Layout(name="body", ratio=1),
            Layout(name="footer", size=3),
        )
        layout["header"].update(self._header())
        layout["nav"].update(self._nav())

        page = self.current_page
        if page == 0:
            layout["body"].update(self._page_overview())
        elif page == 1:
            layout["body"].update(self._page_pnl())
        elif page == 2:
            layout["body"].update(self._page_optimization())
        elif page == 3:
            layout["body"].update(self._page_live())
        elif page == 4:
            layout["body"].update(self._page_ml())
        elif page == 5:
            layout["body"].update(self._page_issues())

        layout["footer"].update(self._footer())
        return layout

    def run(self):
        console = Console()
        with Live(self.render(), refresh_per_second=4, screen=True) as live:
            while not self._stop:
                self._last_refresh = datetime.now()
                live.update(self.render())
                time.sleep(self.refresh_interval)


# =========================================================================
# NON-INTERACTIVE TUI (fallback if no terminal interaction)
# =========================================================================
def render_static_dashboard(results, config):
    """Render the dashboard once, without live update."""
    tui = AuditTUI(results, config)
    console = Console()
    console.print(tui.render())