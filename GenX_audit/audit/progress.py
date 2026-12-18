"""
Live progress tracker for audit checks.
Stable on Windows: uses screen=False + explicit refresh.
"""

import time
from collections import deque
from datetime import datetime

from rich.console import Console, Group
from rich.live import Live
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich import box


class AuditProgress:
    """Live progress dashboard for the audit run."""

    def __init__(self, check_names):
        self.check_names = list(check_names)
        self.current_index = -1
        self.status = {name: 'pending' for name in self.check_names}
        self.timings = {name: 0.0 for name in self.check_names}
        self.started_at = time.time()
        self.logs = deque(maxlen=12)
        self._frame = 0
        self._start_time = time.time()

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def start_check(self, name):
        if name not in self.status:
            return
        self.current_index = self.check_names.index(name)
        self.status[name] = 'running'
        self._start_time = time.time()
        self.log(f"[cyan]▶ {name}[/cyan]")

    def finish_check(self, name, issues_count=0):
        if name not in self.status:
            return
        self.status[name] = 'done'
        self.timings[name] = time.time() - self._start_time
        msg = f"[green]✓ {name}[/green] [dim]({self.timings[name]:.2f}s)[/dim]"
        if issues_count > 0:
            msg += f" [yellow]— {issues_count} issue(s)[/yellow]"
        self.log(msg)

    def fail_check(self, name, error):
        if name not in self.status:
            return
        self.status[name] = 'failed'
        self.timings[name] = time.time() - self._start_time
        self.log(f"[red]✗ {name}: {error}[/red]")

    def log(self, message):
        elapsed = time.time() - self.started_at
        self.logs.append((elapsed, message))
        # Force refresh so log appears immediately
        if self._live is not None:
            try:
                self._live.update(self.render())
            except Exception:
                pass

    # ------------------------------------------------------------------
    # RENDER
    # ------------------------------------------------------------------
    def _header(self):
        self._frame += 1
        spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[self._frame % 10]
        return Panel(
            Align.center(Text(f"{spinner}  🛡️  GENX AUDIT — RUNNING", style="bold cyan")),
            box=box.DOUBLE, border_style="cyan", height=3,
        )

    def _progress_bar(self):
        done = sum(1 for s in self.status.values() if s == 'done')
        total = len(self.check_names) or 1
        pct = done / total
        width = 50
        filled = int(width * pct)
        bar = "█" * filled + "░" * (width - filled)
        elapsed = time.time() - self.started_at

        text = Text()
        text.append(f"[{bar}] ", style="green")
        text.append(f"{done}/{total} ", style="bold white")
        text.append(f"({pct * 100:.0f}%)  ", style="dim")
        text.append(f"Elapsed: {elapsed:.1f}s", style="dim")

        return Panel(Align.center(text), box=box.SIMPLE,
                     border_style="green", height=3)

    def _checks_table(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
        table.add_column("Status", width=3)
        table.add_column("Check", style="cyan")
        table.add_column("Time", justify="right", style="dim")

        for name in self.check_names:
            status = self.status[name]
            t = self.timings.get(name, 0)

            if status == 'done':
                table.add_row("[green]✓[/green]", name, f"{t:.2f}s")
            elif status == 'running':
                table.add_row("[yellow]⠋[/yellow]", f"[bold]{name}[/bold]", "[dim]running…[/dim]")
            elif status == 'failed':
                table.add_row("[red]✗[/red]", f"[red]{name}[/red]", f"{t:.2f}s")
            else:
                table.add_row("[dim]○[/dim]", f"[dim]{name}[/dim]", "")

        return Panel(table, title="📋 Checks", border_style="blue")

    def _log_panel(self):
        table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1))
        table.add_column("Log")

        if not self.logs:
            table.add_row("[dim]Waiting…[/dim]")
        else:
            for elapsed, msg in list(self.logs)[-10:]:
                table.add_row(f"[dim]{elapsed:5.1f}s[/dim] {msg}")

        return Panel(table, title="📣 Live Log", border_style="magenta")

    def render(self):
        layout = Layout()
        layout.split(
            Layout(name="header", size=3),
            Layout(name="progress", size=3),
            Layout(name="body"),
        )
        layout["body"].split_row(
            Layout(name="checks", ratio=1),
            Layout(name="log", ratio=2),
        )
        layout["header"].update(self._header())
        layout["progress"].update(self._progress_bar())
        layout["body"]["checks"].update(self._checks_table())
        layout["body"]["log"].update(self._log_panel())
        return layout


# =========================================================================
# CONTEXT MANAGER
# =========================================================================
class ProgressLive:
    """Context manager that runs a live progress dashboard."""

    def __init__(self, check_names):
        self.progress = AuditProgress(check_names)
        self.progress._live = None
        self.live = None

    def __enter__(self):
        # screen=False is critical for Windows stability
        self.live = Live(
            self.progress.render(),
            refresh_per_second=6,
            screen=False,
            transient=False,
            console=Console(),
        )
        self.live.start()
        self.progress._live = self.live
        time.sleep(0.2)  # let the first render settle
        return self.progress

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.live:
            try:
                time.sleep(0.5)
                self.live.stop()
            except Exception:
                pass
        self.progress._live = None