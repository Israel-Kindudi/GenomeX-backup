"""Render the audit report to the terminal."""

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.text import Text
from rich.align import Align
from rich import box

console = Console()


class TerminalReport:
    def render(self, results, config):
        console.print()
        console.rule("[bold cyan]🛡️  GENX AUDIT REPORT[/bold cyan]", style="cyan")
        console.print()

        # Summary
        total_issues = sum(len(r['issues']) for r in results)
        critical = sum(1 for r in results for (sev, _) in r['issues'] if sev == 'critical')
        warnings = sum(1 for r in results for (sev, _) in r['issues'] if sev == 'warning')

        summary = Table(box=box.DOUBLE, border_style="cyan", show_header=False)
        summary.add_column("Metric", style="bold cyan")
        summary.add_column("Value", justify="right")
        summary.add_row("Checks run", str(len(results)))
        summary.add_row("Total issues", f"[yellow]{total_issues}[/yellow]")
        summary.add_row("Critical", f"[red]{critical}[/red]" if critical else "0")
        summary.add_row("Warnings", f"[yellow]{warnings}[/yellow]" if warnings else "0")
        console.print(summary)
        console.print()

        # Per-check detail
        for r in results:
            self._render_check(r)
            console.print()

        # Final verdict
        if critical > 0:
            console.print(Panel(
                Align.center(Text("❌ AUDIT FAILED — critical issues detected",
                                  style="bold red")),
                border_style="red", box=box.DOUBLE,
            ))
        elif warnings > 0:
            console.print(Panel(
                Align.center(Text("⚠️  AUDIT PASSED WITH WARNINGS",
                                  style="bold yellow")),
                border_style="yellow", box=box.DOUBLE,
            ))
        else:
            console.print(Panel(
                Align.center(Text("✅ AUDIT PASSED — no issues detected",
                                  style="bold green")),
                border_style="green", box=box.DOUBLE,
            ))
        console.print()

    def _render_check(self, result):
        name = result['name']
        stats = result['stats']
        issues = result['issues']

        console.rule(f"[bold cyan]{name}[/bold cyan]", style="cyan")

        if stats:
            t = Table(box=box.ROUNDED, show_header=False, padding=(0, 2))
            t.add_column("Metric", style="cyan")
            t.add_column("Value", justify="right", style="green")
            for k, v in stats.items():
                label = k.replace('_', ' ').title()
                if isinstance(v, float):
                    t.add_row(label, f"{v:.4f}")
                else:
                    t.add_row(label, str(v))
            console.print(t)

        if issues:
            t = Table(box=box.ROUNDED, show_header=False, padding=(0, 1))
            t.add_column("Severity", no_wrap=True)
            t.add_column("Message", style="white")
            for sev, msg in issues:
                if sev == 'critical':
                    t.add_row("[red]CRIT[/red]", msg)
                elif sev == 'warning':
                    t.add_row("[yellow]WARN[/yellow]", msg)
                else:
                    t.add_row("[dim]INFO[/dim]", msg)
            console.print(t)