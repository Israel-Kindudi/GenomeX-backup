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
TARGET_PROFIT_PERCENT = 10.0       # Target profit as % of current balance
MAX_DRAWDOWN_PERCENT = 10.0       # Warning threshold for drawdown bar
REVERSE_LOSS_PERCENT = 25.0       # Reverse a trade when it loses this % of target
ENABLE_REVERSE = True             # Master switch for the reverse feature
REVERSE_COMMENT = "REVERSED"      # Tag for reversed positions
CHECK_INTERVAL_SECONDS = 2
MAX_SLIPPAGE_POINTS = 30
CLOSE_AFTER_TARGET = False
SHOW_DIAGNOSTICS = True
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
    "log": [],
    "peak_equity": 0.0,
    "starting_balance": 0.0,
    "current_dd_pct": 0.0,
    "current_dd_abs": 0.0,
    "wins": 0,
    "losses": 0,
    "reversed_tickets": set(),   # tickets we've already reversed (avoid loops)
    "reversed_count": 0,         # how many reversed positions opened this session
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
# FILLING MODE
# -------------------------------------------------
def get_filling_mode(symbol):
    info = mt5.symbol_info(symbol)
    if info is None:
        return mt5.ORDER_FILLING_IOC
    fm = info.filling_mode
    if fm & 2:
        return mt5.ORDER_FILLING_IOC
    if fm & 1:
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


# -------------------------------------------------
# CLOSE HELPER (single position, with retries)
# -------------------------------------------------
def close_position(pos):
    """Close a single position. Returns (success_bool, retcode, comment)."""
    tick = mt5.symbol_info_tick(pos.symbol)
    if tick is None:
        return False, None, "no tick"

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

    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        alt_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
        alt_modes = [m for m in alt_modes if m != filling]
        for alt in alt_modes:
            request["type_filling"] = alt
            result = mt5.order_send(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                break

    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        return True, result.retcode, result.comment
    rc = result.retcode if result else None
    cm = result.comment if result else "no result"
    return False, rc, cm


# -------------------------------------------------
# OPEN REVERSED POSITION
# -------------------------------------------------
def open_reversed_position(original_pos):
    """
    Open a position in the opposite direction of original_pos,
    with the same volume, tagged REVERSED.
    """
    symbol = original_pos.symbol
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return False, "no tick"

    # Opposite side
    new_type = mt5.ORDER_TYPE_SELL if original_pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
    price = tick.bid if new_type == mt5.ORDER_TYPE_SELL else tick.ask

    # Use a distinct magic to identify reversed trades
    new_magic = (original_pos.magic or 0) + 999

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": original_pos.volume,
        "type": new_type,
        "price": price,
        "deviation": MAX_SLIPPAGE_POINTS,
        "magic": new_magic,
        "comment": REVERSE_COMMENT,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": get_filling_mode(symbol),
    }

    result = mt5.order_send(request)

    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        # Try alternate filling modes
        alt_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN]
        for alt in alt_modes:
            request["type_filling"] = alt
            result = mt5.order_send(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                break

    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        STATE["reversed_count"] += 1
        side = "BUY" if new_type == mt5.ORDER_TYPE_BUY else "SELL"
        msg = f"⟲ Reversed {symbol}: {side} {original_pos.volume:.2f} @ {price:.5f}"
        STATE["log"].append(f"⟲ {msg}")
        console.print(f"[bold bright_magenta]{msg}[/]")
        return True, msg

    rc = result.retcode if result else None
    cm = result.comment if result else "no result"
    msg = f"Reverse FAILED for {symbol}: retcode={rc} – {cm}"
    STATE["log"].append(f"✖ {msg}")
    return False, msg


# -------------------------------------------------
# REVERSE CHECK
# -------------------------------------------------
def check_and_reverse():
    """
    Scan positions; for each losing position whose loss exceeds
    REVERSE_LOSS_PERCENT of the target, close it and open the opposite.
    Returns count of reverses performed this cycle.
    """
    if not ENABLE_REVERSE:
        return 0

    target = STATE["target_amount"]
    if target <= 0:
        return 0

    threshold = target * (REVERSE_LOSS_PERCENT / 100.0)
    reversed_now = 0

    for pos in STATE["positions"]:
        if pos.ticket in STATE["reversed_tickets"]:
            continue
        if pos.profit > -threshold:      # Not losing enough
            continue

        # Skip if this is already a reversed position (comment match)
        if pos.comment == REVERSE_COMMENT:
            STATE["reversed_tickets"].add(pos.ticket)
            continue

        # Close the loser
        ok, rc, cm = close_position(pos)
        if not ok:
            STATE["log"].append(f"✖ Close failed {pos.ticket}: {rc} – {cm}")
            continue

        STATE["reversed_tickets"].add(pos.ticket)
        STATE["log"].append(
            f"⟲ Closed loser {pos.ticket} {pos.symbol} {pos.profit:+.2f} "
            f"(hit {REVERSE_LOSS_PERCENT:.0f}% of target)"
        )

        # Open the reverse
        open_reversed_position(pos)
        reversed_now += 1

    return reversed_now


# -------------------------------------------------
# CLOSE ALL POSITIONS
# -------------------------------------------------
def close_all_positions():
    positions = mt5.positions_get()
    if not positions:
        return 0, 0

    closed, failed = 0, 0
    errors = []

    for pos in positions:
        ok, rc, cm = close_position(pos)
        if ok:
            closed += 1
            if pos.profit >= 0:
                STATE["wins"] += 1
            else:
                STATE["losses"] += 1
            STATE["log"].append(f"✔ Closed {pos.ticket} {pos.symbol} {pos.profit:+.2f}")
        else:
            failed += 1
            errors.append(f"{pos.ticket} {pos.symbol}: retcode={rc} – {cm}")

    STATE["log"] = STATE["log"][-15:]

    for e in errors:
        console.print(f"[red]  ✖ {e}[/]")
        STATE["log"].append(f"✖ {e}")

    return closed, failed


# -------------------------------------------------
# DIAGNOSTICS
# -------------------------------------------------
def diagnose_symbols():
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
            p.symbol, trade_mode, str(fm),
            "[bright_green]✔[/]" if fm & 1 else "[dim]—[/]",
            "[bright_green]✔[/]" if fm & 2 else "[dim]—[/]",
            f"[bright_yellow]{chosen_name}[/]",
        )

    console.print(table)
    time.sleep(2)


# -------------------------------------------------
# HELPERS
# -------------------------------------------------
def make_bar(pct, width=20, fill="█", empty="░",
             color_low="bright_green", color_mid="yellow", color_high="bright_red",
             invert=False, mid_threshold=50, high_threshold=80):
    pct = max(0.0, min(pct, 100.0))
    filled = int(width * pct / 100)
    bar = fill * filled + empty * (width - filled)

    if invert:
        if pct >= high_threshold:
            color = color_high
        elif pct >= mid_threshold:
            color = color_mid
        else:
            color = color_low
    else:
        if pct >= high_threshold:
            color = color_low
        elif pct >= mid_threshold:
            color = color_mid
        else:
            color = color_high
    return bar, color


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

    margin_level = (acc.equity / acc.margin * 100) if acc.margin > 0 else 0.0
    if margin_level == 0:
        ml_str, ml_color = "∞", "bright_green"
    elif margin_level < 100:
        ml_str, ml_color = f"{margin_level:.1f}%", "bright_red"
    elif margin_level < 200:
        ml_str, ml_color = f"{margin_level:.1f}%", "yellow"
    else:
        ml_str, ml_color = f"{margin_level:.1f}%", "bright_green"

    fm_pct = (acc.margin_free / acc.equity * 100) if acc.equity > 0 else 0.0
    fm_color = "bright_green" if fm_pct > 50 else ("yellow" if fm_pct > 20 else "bright_red")

    session_pnl = acc.equity - STATE["starting_balance"]
    sp_color = "bright_green" if session_pnl >= 0 else "bright_red"

    table = Table.grid(expand=True, padding=(0, 2))
    table.add_column(justify="left", style="dim white")
    table.add_column(justify="right", style="bold white")
    table.add_row("Login", f"{acc.login}")
    table.add_row("Server", f"{acc.server}")
    table.add_row("Leverage", f"1:{acc.leverage}")
    table.add_row("", "")
    table.add_row("Balance", f"[bright_green]{acc.balance:,.2f}[/]")
    table.add_row("Equity", f"{acc.equity:,.2f}")
    table.add_row("Margin", f"{acc.margin:,.2f}")
    table.add_row("Free Margin", f"[{fm_color}]{acc.margin_free:,.2f} ({fm_pct:.1f}%)[/]")
    table.add_row("Margin Level", f"[{ml_color}]{ml_str}[/]")
    table.add_row("", "")
    table.add_row("Floating PnL", f"[{pnl_color}]{pnl:+,.2f}[/]")
    table.add_row("Session PnL", f"[{sp_color}]{session_pnl:+,.2f}[/]")
    table.add_row("Peak Equity", f"[cyan]{STATE['peak_equity']:,.2f}[/]")

    return Panel(table, title="[bold]👤 Account[/]", border_style="bright_blue", box=box.ROUNDED)


def build_targets_panel():
    target = STATE["target_amount"]
    pnl = STATE["total_pnl"]

    pct = max(0.0, min(pnl / target * 100, 100.0)) if target > 0 else 0.0
    profit_bar, profit_color = make_bar(pct, width=30, invert=False,
                                        mid_threshold=50, high_threshold=100)

    dd_pct = STATE["current_dd_pct"]
    dd_scaled = min(dd_pct / MAX_DRAWDOWN_PERCENT * 100, 100.0) if MAX_DRAWDOWN_PERCENT > 0 else 0
    dd_bar, dd_color = make_bar(dd_scaled, width=30, invert=True,
                                mid_threshold=30, high_threshold=70)

    txt = Text()
    txt.append("Profit   ", style="dim white")
    txt.append(f"{profit_bar}  ", style=profit_color)
    txt.append(f"{pct:5.1f}%", style=f"bold {profit_color}")
    txt.append(f"  ({pnl:+,.2f})\n", style="bright_green" if pnl >= 0 else "bright_red")

    txt.append("Drawdown ", style="dim white")
    txt.append(f"{dd_bar}  ", style=dd_color)
    txt.append(f"{dd_pct:5.1f}%", style=f"bold {dd_color}")
    txt.append(f"  (-{STATE['current_dd_abs']:,.2f})\n", style="bright_red" if dd_pct > 0 else "dim white")

    txt.append("\n")
    txt.append("Target:   ", style="dim white")
    txt.append(f"{target:,.2f}", style="bright_yellow")
    txt.append("     Remaining: ", style="dim white")
    txt.append(f"{max(target - pnl, 0):,.2f}", style="bright_magenta")

    return Panel(Align.center(txt, vertical="middle"),
                 title="[bold]🎯 Targets & Risk[/]",
                 border_style="bright_cyan", box=box.ROUNDED)


def build_profit_target_panel():
    acc = STATE["account"]
    if acc is None:
        return Panel("[red]No data[/]", title="Profit Target", border_style="red")

    balance = acc.balance
    target_amount = STATE["target_amount"]
    pnl = STATE["total_pnl"]
    remaining = max(target_amount - pnl, 0)
    pct = max(0.0, min((pnl / target_amount * 100) if target_amount > 0 else 0, 100.0))

    # Reverse trigger amount in money and status
    reverse_amount = target_amount * (REVERSE_LOSS_PERCENT / 100.0)
    reverse_enabled = ENABLE_REVERSE
    rev_color = "bright_magenta" if reverse_enabled else "dim white"
    rev_label = f"-{REVERSE_LOSS_PERCENT:.0f}%  (-{reverse_amount:,.2f} {acc.currency})"
    if not reverse_enabled:
        rev_label += "  [disabled]"

    big = Text()
    big.append(f"{target_amount:,.2f}", style="bold bright_yellow")
    big.append(f" {acc.currency}", style="bold yellow")
    big.append("\n")
    big.append(f"{TARGET_PROFIT_PERCENT}% of balance ", style="dim white")
    big.append(f"({balance:,.2f})", style="dim cyan")

    sub = Text()
    sub.append("\n\nProgress  ", style="dim white")
    sub.append(f"{pct:5.1f}%", style=f"bold {'bright_green' if pct >= 100 else 'bright_cyan'}")
    sub.append("     Remaining  ", style="dim white")
    sub.append(f"{remaining:,.2f}\n\n", style="bold bright_magenta")
    sub.append("⟲ Reversing at  ", style=f"bold {rev_color}")
    sub.append(rev_label, style=f"bold {rev_color}")

    border = "bright_yellow" if reverse_enabled else "yellow"
    return Panel(Align.center(Group(Align.center(big), Align.center(sub)), vertical="middle"),
                 title="[bold]🎯 Current Profit Target[/]",
                 border_style=border, box=box.HEAVY)

def build_positions_table():
    positions = sorted(STATE["positions"], key=lambda p: -p.profit)
    table = Table(
        title=f"[bold]📊 Open Positions ({len(positions)})[/]",
        box=box.SIMPLE_HEAVY,
        border_style="bright_magenta",
        header_style="bold bright_white on grey23",
        expand=True,
        show_lines=False,
    )
    table.add_column("Ticket", justify="right", style="dim cyan")
    table.add_column("Tag", justify="center", width=4)
    table.add_column("Symbol", style="bold white")
    table.add_column("Side", justify="center")
    table.add_column("Volume", justify="right")
    table.add_column("Open", justify="right")
    table.add_column("Current", justify="right")
    table.add_column("Swap", justify="right")
    table.add_column("Profit", justify="right")

    if not positions:
        table.add_row("—", "", "[dim]No open positions[/]", "", "", "", "", "", "")
        return table

    for p in positions:
        pnl_color = "bright_green" if p.profit >= 0 else "bright_red"
        side = "[bright_green]▲ BUY[/]" if p.type == mt5.ORDER_TYPE_BUY else "[bright_red]▼ SELL[/]"
        tick = mt5.symbol_info_tick(p.symbol)
        current = tick.bid if tick else 0.0

        # Tag: ⟲ for reversed, ▲▼ for normal
        if p.comment == REVERSE_COMMENT:
            tag = "[bold bright_magenta]⟲[/]"
            symbol_str = f"[bold bright_magenta]{p.symbol}[/]"
        else:
            tag = "[dim]·[/]"
            symbol_str = p.symbol

        table.add_row(
            str(p.ticket),
            tag,
            symbol_str,
            side,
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

    wins = STATE["wins"]
    losses = STATE["losses"]
    total = wins + losses
    wr = (wins / total * 100) if total > 0 else 0.0
    wr_color = "bright_green" if wr >= 60 else ("yellow" if wr >= 40 else "bright_red")

    rev_count = STATE["reversed_count"]
    rev_color = "bright_magenta" if rev_count > 0 else "dim white"

    txt = Text()
    txt.append("● ", style=color)
    txt.append(status, style=f"bold {color}")
    txt.append("\n\nLast action: ", style="dim white")
    txt.append(STATE["last_action"], style="white")
    txt.append("\nAt: ", style="dim white")
    txt.append(STATE["last_action_time"], style="dim cyan")
    txt.append("\n\nClosed: ", style="dim white")
    txt.append(f"{wins}W", style="bright_green")
    txt.append(" / ", style="dim white")
    txt.append(f"{losses}L", style="bright_red")
    txt.append("   Win rate: ", style="dim white")
    txt.append(f"{wr:.0f}%", style=f"bold {wr_color}")
    txt.append("\nReversed: ", style="dim white")
    txt.append(f"⟲ {rev_count}", style=f"bold {rev_color}")
    txt.append("   Trigger: ", style="dim white")
    txt.append(f"-{REVERSE_LOSS_PERCENT:.0f}% of target", style="bright_magenta")
    txt.append("\n\nTarget: ", style="dim white")
    txt.append(f"{TARGET_PROFIT_PERCENT}%", style="bright_yellow")
    txt.append("   Max DD: ", style="dim white")
    txt.append(f"{MAX_DRAWDOWN_PERCENT}%", style="bright_red")

    return Panel(txt, title="[bold]⚙ Status[/]", border_style=color, box=box.ROUNDED)


def build_log_panel():
    lines = STATE["log"][-6:] or ["[dim]No events yet[/]"]
    txt = Text()
    for line in lines:
        if line.startswith("⟲"):
            txt.append(line + "\n", style="bold bright_magenta")
        elif line.startswith("✔"):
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
        Layout(name="targets", ratio=2),
        Layout(name="profit_target", ratio=2),
        Layout(name="status", ratio=2),
    )
    layout["right"].split_column(
        Layout(name="positions", ratio=3),
        Layout(name="log", ratio=1),
    )

    layout["header"].update(build_header())
    layout["left"]["account"].update(build_account_panel())
    layout["left"]["targets"].update(build_targets_panel())
    layout["left"]["profit_target"].update(build_profit_target_panel())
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
# STATE UPDATE
# -------------------------------------------------
def update_state():
    acc = mt5.account_info()
    if acc is None:
        STATE["status"] = "Connection lost – retrying..."
        return

    if STATE["starting_balance"] == 0.0:
        STATE["starting_balance"] = acc.balance

    STATE["account"] = acc
    positions = mt5.positions_get()
    STATE["positions"] = list(positions) if positions else []
    STATE["total_pnl"] = sum(p.profit for p in STATE["positions"])
    STATE["target_amount"] = acc.balance * (TARGET_PROFIT_PERCENT / 100.0)

    if acc.equity > STATE["peak_equity"]:
        STATE["peak_equity"] = acc.equity

    if STATE["peak_equity"] > 0:
        dd_abs = STATE["peak_equity"] - acc.equity
        dd_pct = dd_abs / STATE["peak_equity"] * 100
        STATE["current_dd_abs"] = max(dd_abs, 0)
        STATE["current_dd_pct"] = max(dd_pct, 0)
    else:
        STATE["current_dd_abs"] = 0
        STATE["current_dd_pct"] = 0


# -------------------------------------------------
# MAIN
# -------------------------------------------------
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

                # 1) Reverse check (runs before profit target check)
                reversed_now = check_and_reverse()
                if reversed_now:
                    STATE["last_action"] = f"⟲ Reversed {reversed_now} position(s)"
                    STATE["last_action_time"] = datetime.now().strftime("%H:%M:%S")
                    time.sleep(1)
                    update_state()
                    live.update(build_layout())

                # 2) Profit target check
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