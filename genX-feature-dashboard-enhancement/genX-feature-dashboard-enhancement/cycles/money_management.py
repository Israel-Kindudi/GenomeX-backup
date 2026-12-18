import MetaTrader5 as mt5
import time
import sys
from datetime import datetime
from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.live import Live
from rich.text import Text
from rich.align import Align
from rich import box

# ================= CONFIGURATION =================
TARGET_PROFIT_PERCENT = 10.0     # Target profit as % of current balance
CHECK_INTERVAL_SECONDS = 2      # How often to refresh
MAX_SLIPPAGE_POINTS = 30        # Slippage tolerance (raise to 50 if requotes)
CLOSE_AFTER_TARGET = False      # True = shutdown after closing, False = keep monitoring
SHOW_DIAGNOSTICS = True         # Print a symbol diagnostics table on startup
# =================================================

console = Console()

STATE = {
    "status": "Initializing...",
    "last_action": "—",
    "last_action_time": "—",
    "positions": [],
    "account": None,
    "total_pnl": 0.0,
    "target_amount": 0.0,
    "start_time": datetime.now(),
    "log": [],  # rolling error/action log
}


# -------------------------------------------------
# MT5 CONNECTION
# -------------------------------------------------
def initialize_mt5():
    if not mt5.initialize():
        console.print(f"[bold red]✖ MT5 initialize() failed:[/] {mt5.last_error()}")
        sys.exit(1)
    console.print("[bold green]✔ Connected to MetaTrader 5[/]")
    time.sleep(0.5)


# -------------------------------------------------
# FILLING MODE DETECTION
# -------------------------------------------------
def get_filling_mode(symbol):
    """
    Return the correct ORDER_FILLING_* flag for the given symbol.
    symbol_info().filling_mode is a bitmask: 1 = FOK, 2 = IOC.
    """
    info = mt5.symbol_info(symbol)
    if info is None:
        return mt5.ORDER_FILLING_IOC

    fm = info.filling_mode
    if fm & 2:      # IOC supported
        return mt5.ORDER_FILLING_IOC
    if fm & 1:      # FOK supported
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


# -------------------------------------------------
# POSITION CLOSING
# -------------------------------------------------
def close_all_positions():
    """Close every open position, auto-selecting the correct filling mode."""
    positions = mt5.positions_get()
    if not positions:
        return 0, 0

    closed, failed = 0, 0
    errors = []

    for pos in positions:
        tick = mt5.symbol_info_tick(pos.symbol)
        if tick is None:
            failed += 1
            errors.append(f"{pos.ticket}: no tick data")
            continue

        order_type = mt5.ORDER_TYPE_BUY if pos.type == mt5.ORDER_TYPE_SELL else mt5.ORDER_TYPE_SELL
        price = tick.ask if order_type == mt5.ORDER_TYPE_BUY else tick.bid

        filling = get_filling_mode(pos.symbol)

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "volume": pos.volume,
            "type": order_type,
            "position": pos.ticket,
            "price": price,
            "deviation": MAX_SLIPPAGE_POINTS,
            "magic": pos.magic,
            "comment": "Profit Lock",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": filling,
        }

        result = mt5.order_send(request)

        # Retry with alternate filling modes if the first attempt fails
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            alt_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
            alt_modes = [m for m in alt_modes if m != filling]
            for alt in alt_modes:
                request["type_filling"] = alt
                result = mt5.order_send(request)
                if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                    break

        if result and result.retcode == mt5.TRADE_RETCODE_DONE:
            closed += 1
            STATE["log"].append(f"✔ Closed {pos.ticket} {pos.symbol}")
        else:
            failed += 1
            rc = result.retcode if result else "None"
            cm = result.comment if result else "no result"
            errors.append(f"{pos.ticket} {pos.symbol}: retcode={rc} – {cm}")

    # Trim log to last 10 entries
    STATE["log"] = STATE["log"][-10:]

    for e in errors:
        console.print(f"[red]  ✖ {e}[/]")
        STATE["log"].append(f"✖ {e}")

    return closed, failed


# -------------------------------------------------
# DIAGNOSTICS
# -------------------------------------------------
def diagnose_symbols():
    """Print filling modes and trade modes for every open symbol."""
    positions = mt5.positions_get()
    if not positions:
        console.print("[yellow]No open positions to diagnose.[/]")
        return

    seen = set()
    table = Table(title="Symbol Trade Mode Diagnostics", box=box.SIMPLE_HEAVY,
                  header_style="bold bright_white on grey23")
    table.add_column("Symbol", style="bold white")
    table.add_column("Trade Mode", justify="center")
    table.add_column("Filling Mask", justify="center")
    table.add_column("FOK?", justify="center")
    table.add_column("IOC?", justify="center")
    table.add_column("Chosen", justify="center")

    for p in positions:
        if p.symbol in seen:
            continue
        seen.add(p.symbol)

        info = mt5.symbol_info(p.symbol)
        if info is None:
            table.add_row(p.symbol, "[red]no info[/]", "—", "—", "—", "—")
            continue

        fm = info.filling_mode
        trade_mode_map = {
            mt5.SYMBOL_TRADE_MODE_DISABLED: "Disabled",
            mt5.SYMBOL_TRADE_MODE_LONGONLY: "Long only",
            mt5.SYMBOL_TRADE_MODE_SHORTONLY: "Short only",
            mt5.SYMBOL_TRADE_MODE_CLOSEONLY: "Close only",
            mt5.SYMBOL_TRADE_MODE_FULL: "Full",
        }
        trade_mode = trade_mode_map.get(info.trade_mode, str(info.trade_mode))

        chosen = get_filling_mode(p.symbol)
        chosen_name = {
            mt5.ORDER_FILLING_FOK: "FOK",
            mt5.ORDER_FILLING_IOC: "IOC",
            mt5.ORDER_FILLING_RETURN: "RETURN",
        }.get(chosen, "?")

        table.add_row(
            p.symbol,
            trade_mode,
            str(fm),
            "[bright_green]✔[/]" if fm & 1 else "[dim]—[/]",
            "[bright_green]✔[/]" if fm & 2 else "[dim]—[/]",
            f"[bright_yellow]{chosen_name}[/]",
        )

    console.print(table)
    time.sleep(2)


# -------------------------------------------------
# DASHBOARD BUILDERS
# -------------------------------------------------
def build_header():
    now = datetime.now().strftime("%Y-%m-%d  %H:%M:%S")
    elapsed = str(datetime.now() - STATE["start_time"]).split(".")[0]
    title = Text("◆ MT5  PROFIT  LOCK  MONITOR ◆", style="bold bright_cyan", justify="center")
    sub = Text(f"Session uptime: {elapsed}    |    {now}", style="dim white", justify="center")
    return Panel(Align.center(Group(title, sub)), border_style="bright_cyan", box=box.DOUBLE)


def build_account_panel():
    acc = STATE["account"]
    if acc is None:
        return Panel("[red]No account data[/]", title="Account", border_style="red")

    pnl = STATE["total_pnl"]
    pnl_color = "bright_green" if pnl >= 0 else "bright_red"
    target = STATE["target_amount"]

    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(justify="left", style="dim white")
    table.add_column(justify="right", style="bold white")
    table.add_row("Login", f"{acc.login}")
    table.add_row("Server", f"{acc.server}")
    table.add_row("Currency", f"{acc.currency}")
    table.add_row("Leverage", f"1:{acc.leverage}")
    table.add_row("", "")
    table.add_row("Balance", f"[bright_green]{acc.balance:,.2f}[/]")
    table.add_row("Equity", f"{acc.equity:,.2f}")
    table.add_row("Margin", f"{acc.margin:,.2f}")
    table.add_row("Free Margin", f"{acc.margin_free:,.2f}")
    table.add_row("", "")
    table.add_row("Floating PnL", f"[{pnl_color}]{pnl:+,.2f}[/]")
    table.add_row("Target", f"[bright_yellow]{target:,.2f}[/]")

    return Panel(table, title="[bold]👤 Account[/]", border_style="bright_blue", box=box.ROUNDED)


def build_progress_panel():
    target = STATE["target_amount"]
    pnl = STATE["total_pnl"]

    if target <= 0:
        pct = 0.0
    else:
        pct = max(0.0, min(pnl / target * 100, 100.0))

    bar_width = 30
    filled = int(bar_width * pct / 100)
    bar = "█" * filled + "░" * (bar_width - filled)

    bar_color = "bright_green" if pct >= 100 else ("yellow" if pct >= 50 else "cyan")

    text = Text()
    text.append(f"{bar}  ", style=bar_color)
    text.append(f"{pct:5.1f}%\n\n", style=f"bold {bar_color}")
    text.append("Current PnL: ", style="dim white")
    text.append(f"{pnl:+,.2f}\n", style="bright_green" if pnl >= 0 else "bright_red")
    text.append("Target:      ", style="dim white")
    text.append(f"{target:,.2f}\n", style="bright_yellow")
    text.append("Remaining:   ", style="dim white")
    remaining = max(target - pnl, 0)
    text.append(f"{remaining:,.2f}", style="bright_magenta")

    return Panel(Align.center(text, vertical="middle"),
                 title="[bold]🎯 Profit Target Progress[/]",
                 border_style=bar_color, box=box.ROUNDED)


def build_positions_table():
    positions = STATE["positions"]
    table = Table(
        title=f"[bold]📊 Open Positions ({len(positions)})[/]",
        box=box.SIMPLE_HEAVY,
        border_style="bright_magenta",
        header_style="bold bright_white on grey23",
        expand=True,
        show_lines=False,
    )
    table.add_column("Ticket", justify="right", style="dim cyan")
    table.add_column("Symbol", style="bold white")
    table.add_column("Type", justify="center")
    table.add_column("Volume", justify="right")
    table.add_column("Open", justify="right")
    table.add_column("Current", justify="right")
    table.add_column("Swap", justify="right")
    table.add_column("Profit", justify="right")

    if not positions:
        table.add_row("—", "[dim]No open positions[/]", "", "", "", "", "", "")
        return table

    for p in positions:
        pnl_color = "bright_green" if p.profit >= 0 else "bright_red"
        type_str = "[bright_green]BUY[/]" if p.type == mt5.ORDER_TYPE_BUY else "[bright_red]SELL[/]"
        tick = mt5.symbol_info_tick(p.symbol)
        current = tick.bid if tick else 0.0

        table.add_row(
            str(p.ticket),
            p.symbol,
            type_str,
            f"{p.volume:.2f}",
            f"{p.price_open:.5f}",
            f"{current:.5f}",
            f"{p.swap:+.2f}",
            f"[{pnl_color}]{p.profit:+,.2f}[/]",
        )
    return table


def build_status_panel():
    status = STATE["status"]
    color = "bright_green" if "Monitoring" in status else (
        "bright_yellow" if ("Target" in status or "Closing" in status) else "bright_red"
    )
    txt = Text()
    txt.append("● ", style=color)
    txt.append(status, style=f"bold {color}")
    txt.append("\n\nLast action: ", style="dim white")
    txt.append(STATE["last_action"], style="white")
    txt.append("\nAt: ", style="dim white")
    txt.append(STATE["last_action_time"], style="dim cyan")
    txt.append("\n\nTarget: ", style="dim white")
    txt.append(f"{TARGET_PROFIT_PERCENT}% of balance", style="bright_yellow")
    txt.append("\nRefresh: ", style="dim white")
    txt.append(f"{CHECK_INTERVAL_SECONDS}s", style="dim cyan")

    return Panel(txt, title="[bold]⚙ Status[/]", border_style=color, box=box.ROUNDED)


def build_log_panel():
    lines = STATE["log"][-5:] or ["[dim]No events yet[/]"]
    txt = Text()
    for line in lines:
        if line.startswith("✔"):
            txt.append(line + "\n", style="bright_green")
        elif line.startswith("✖"):
            txt.append(line + "\n", style="bright_red")
        else:
            txt.append(line + "\n", style="white")
    return Panel(txt, title="[bold]📜 Recent Events[/]", border_style="grey50", box=box.ROUNDED)


def build_layout():
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body", ratio=1),
        Layout(name="footer", size=3),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=1),
        Layout(name="right", ratio=2),
    )
    layout["left"].split_column(
        Layout(name="account", ratio=3),
        Layout(name="progress", ratio=2),
        Layout(name="status", ratio=2),
    )
    layout["right"].split_column(
        Layout(name="positions", ratio=3),
        Layout(name="log", ratio=1),
    )

    layout["header"].update(build_header())
    layout["left"]["account"].update(build_account_panel())
    layout["left"]["progress"].update(build_progress_panel())
    layout["left"]["status"].update(build_status_panel())
    layout["right"]["positions"].update(build_positions_table())
    layout["right"]["log"].update(build_log_panel())

    footer = Panel(
        Align.center(Text("Press Ctrl+C to stop the monitor", style="dim white")),
        border_style="grey50", box=box.ROUNDED,
    )
    layout["footer"].update(footer)
    return layout


# -------------------------------------------------
# STATE UPDATE + MAIN LOOP
# -------------------------------------------------
def update_state():
    acc = mt5.account_info()
    if acc is None:
        STATE["status"] = "Connection lost – retrying..."
        return

    STATE["account"] = acc
    positions = mt5.positions_get()
    STATE["positions"] = list(positions) if positions else []
    STATE["total_pnl"] = sum(p.profit for p in STATE["positions"])
    STATE["target_amount"] = acc.balance * (TARGET_PROFIT_PERCENT / 100.0)


def main():
    initialize_mt5()

    if SHOW_DIAGNOSTICS:
        diagnose_symbols()

    STATE["status"] = "Monitoring..."
    with Live(build_layout(), console=console, refresh_per_second=4, screen=True) as live:
        try:
            while True:
                update_state()
                live.update(build_layout())

                target = STATE["target_amount"]
                pnl = STATE["total_pnl"]

                if target > 0 and pnl >= target and STATE["positions"]:
                    STATE["status"] = "Target reached – Closing positions..."
                    live.update(build_layout())

                    closed, failed = close_all_positions()
                    STATE["last_action"] = f"Closed {closed} | Failed {failed}"
                    STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    STATE["status"] = "All positions closed ✔"

                    time.sleep(1)
                    update_state()
                    live.update(build_layout())

                    if CLOSE_AFTER_TARGET:
                        time.sleep(2)
                        break

                time.sleep(CHECK_INTERVAL_SECONDS)

        except KeyboardInterrupt:
            STATE["status"] = "Stopped by user"
            live.update(build_layout())
            time.sleep(1)

    mt5.shutdown()
    console.print("\n[bold green]✔ MT5 connection closed. Goodbye.[/]")


if __name__ == "__main__":
    main()