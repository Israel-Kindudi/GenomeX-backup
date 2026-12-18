"""GenX Audit CLI with proper live progress feedback."""

import os
import sys
import argparse
import yaml
from pathlib import Path

from rich.console import Console

from .loader import GenXLoader
from .checks import CHECKS
from .reports.terminal_report import TerminalReport
from .reports.json_report import JSONReport
from .reports.html_report import HTMLReport
from .reports.tui import AuditTUI
from .progress import ProgressLive
from .utils import sanitize_path, validate_path, timestamp

console = Console()


def load_config(path):
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return yaml.safe_load(f) or {}


def parse_args():
    p = argparse.ArgumentParser(description="GenX Audit Tool")
    p.add_argument("--genx-root", type=str, help="Path to GenX project root")
    p.add_argument("--config", type=str, default="config.yaml", help="Config file")
    p.add_argument("--checks", type=str, help="Comma-separated list of checks")
    p.add_argument("--output", type=str, help="Output file path")
    p.add_argument("--format", choices=['terminal', 'tui', 'html', 'json'],
                   default=None, help="Output format")
    p.add_argument("--no-interactive", action="store_true")
    p.add_argument("--no-progress", action="store_true")
    return p.parse_args()


def resolve_genx_root(args, config):
    sources = [
        ("--genx-root", args.genx_root),
        ("config.yaml", config.get('genx_root')),
        ("GENX_ROOT env var", os.environ.get('GENX_ROOT')),
    ]
    for label, value in sources:
        if value:
            return sanitize_path(value), label
    return None, None


def main():
    args = parse_args()
    config = load_config(args.config)

    genx_root, source = resolve_genx_root(args, config)
    if not genx_root:
        console.print("[red]❌ No GenX root specified.[/red]")
        console.print("Use --genx-root, config.yaml, or GENX_ROOT env var")
        sys.exit(1)

    ok, msg = validate_path(genx_root)
    if not ok:
        console.print(f"[red]❌ {msg}[/red]")
        sys.exit(1)

    console.print(f"[green]✅ GenX root:[/green] {genx_root}")
    console.print(f"[dim]   (source: {source})[/dim]\n")

    # ---- Resolve checks ----
    enabled = args.checks.split(",") if args.checks else config.get('checks', list(CHECKS.keys()))
    enabled = [c.strip() for c in enabled if c.strip() in CHECKS]

    if not enabled:
        console.print("[red]❌ No valid checks selected.[/red]")
        sys.exit(1)

    results = []

    use_progress = not args.no_progress

    # ==================================================================
    # EVERYTHING SLOW GOES INSIDE THE PROGRESS CONTEXT
    # ==================================================================
    if use_progress:
        with ProgressLive(enabled) as prog:
            # 1. LOAD GENX ARTIFACTS (inside progress!)
            prog.log("[cyan]Loading GenX artifacts…[/cyan]")
            try:
                loader = GenXLoader(genx_root, progress_hook=prog.log)
                prog.log(f"[green]✓ Loaded ({len(loader.cache)} files cached)[/green]")
            except Exception as e:
                prog.log(f"[red]✗ Loader failed: {e}[/red]")
                sys.exit(1)

            # 2. RUN CHECKS
            for name in enabled:
                prog.start_check(name)
                try:
                    check_class = CHECKS[name]
                    check = check_class(loader, config)

                    # Give checks a way to log to the dashboard
                    if hasattr(check, 'set_logger'):
                        check.set_logger(prog.log)

                    result = check.run()
                    issues_count = len(result.get('issues', []))
                    prog.finish_check(name, issues_count)
                    results.append(result)
                except Exception as e:
                    import traceback
                    prog.fail_check(name, str(e))
                    traceback.print_exc()
                    results.append({
                        'name': getattr(CHECKS[name], 'NAME', name),
                        'stats': {},
                        'issues': [('critical', f'Check crashed: {e}')],
                    })
    else:
        # ---- No-progress path ----
        console.print("[cyan]Loading GenX artifacts…[/cyan]")
        try:
            loader = GenXLoader(genx_root)
        except Exception as e:
            console.print(f"[red]❌ Loader failed: {e}[/red]")
            sys.exit(1)

        for name in enabled:
            console.print(f"[cyan]▶ {name}[/cyan]")
            try:
                check = CHECKS[name](loader, config)
                result = check.run()
                issues_count = len(result.get('issues', []))
                style = "green" if issues_count == 0 else "yellow"
                console.print(f"[{style}]  ✓ {name} ({issues_count} issues)[/{style}]")
                results.append(result)
            except Exception as e:
                console.print(f"[red]  ✗ {name}: {e}[/red]")
                results.append({
                    'name': getattr(CHECKS[name], 'NAME', name),
                    'stats': {},
                    'issues': [('critical', f'Check crashed: {e}')],
                })

    # ==================================================================
    # REPORT
    # ==================================================================
    console.print()
    console.rule("[bold cyan]Audit complete[/bold cyan]", style="cyan")
    console.print()

    fmt = args.format or config.get('output', {}).get('format', 'terminal')

    if fmt == 'tui' and not args.no_interactive:
        tui = AuditTUI(results, config)
        try:
            tui.run()
        except KeyboardInterrupt:
            pass
    elif fmt == 'html':
        path = args.output or f"reports/audit_{timestamp()}.html"
        HTMLReport().save(results, path)
        console.print(f"💾 HTML report saved to {path}")
    elif fmt == 'json':
        path = args.output or f"reports/audit_{timestamp()}.json"
        JSONReport().save(results, path)
        console.print(f"💾 JSON report saved to {path}")
    else:
        TerminalReport().render(results, config)
        if args.output:
            JSONReport().save(results, args.output)
            console.print(f"\n💾 Report also saved to {args.output}")


if __name__ == "__main__":
    main()