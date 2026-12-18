"""
admin_cli.py — Command-line tool to manage users and licenses for the GenX Bridge.

Run:
    python admin_cli.py --help
    python admin_cli.py gen-secret
    python admin_cli.py init
    python admin_cli.py create-user alice --plan pro
    python admin_cli.py issue-license alice --days 30 --cap 7
    python admin_cli.py list-users
    python admin_cli.py list-licenses alice
    python admin_cli.py show-license "GENX-..."
    python admin_cli.py revoke-license "GENX-..."
    python admin_cli.py reset-hw "GENX-..."
    python admin_cli.py disable-user alice
    python admin_cli.py enable-user alice
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import sys
from datetime import datetime, timedelta, timezone

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Confirm
from rich.text import Text
from rich import box

import auth_service as auth

console = Console()


# ============================================================
# HELPERS
# ============================================================
def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _prompt_password() -> str:
    """Prompt for a password twice, return sha256 hex."""
    while True:
        p1 = getpass.getpass("Password: ")
        p2 = getpass.getpass("Confirm:  ")
        if p1 != p2:
            console.print("[red]Passwords do not match. Try again.[/]")
            continue
        if len(p1) < 6:
            console.print("[red]Password must be at least 6 characters.[/]")
            continue
        return _sha256(p1)


def _short_key(key: str, width: int = 28) -> str:
    if len(key) <= width:
        return key
    return key[:width] + "…"


def _header(title: str) -> None:
    console.print()
    console.print(Panel(
        Text(title, style="bold bright_cyan", justify="center"),
        border_style="bright_cyan", box=box.DOUBLE,
    ))
    console.print()


# ============================================================
# COMMANDS
# ============================================================
def cmd_init(args):
    auth.init_db()
    console.print(f"[bright_green]✔ Auth DB initialized[/] at {auth.DB_PATH}")


def cmd_gen_secret(args):
    """Print a GENX_LICENSE_SECRET value for use in .env"""
    secret = auth.gen_secret()
    console.print(f"[dim]Add this to your .env file (and keep it safe):[/]")
    console.print()
    console.print(f"[bold bright_yellow]GENX_LICENSE_SECRET={secret}[/]")
    console.print()
    console.print("[dim]If this value changes, all existing licenses become invalid.[/]")


def cmd_create_user(args):
    _header("Create New User")

    # Check existence first
    if auth.get_user_by_username(args.username):
        console.print(f"[red]✖ Username '{args.username}' already exists.[/]")
        sys.exit(1)

    console.print(f"Creating user: [bold]{args.username}[/]")
    console.print(f"Plan:         [yellow]{args.plan}[/]")
    console.print()

    pw_hash = _prompt_password()

    try:
        user = auth.create_user(
            username=args.username,
            sha256_hex=pw_hash,
            plan=args.plan,
            notes=args.notes or "",
        )
    except ValueError as e:
        console.print(f"[red]✖ {e}[/]")
        sys.exit(1)

    console.print()
    console.print(Panel(
        f"[bright_green]✔ User created[/]\n\n"
        f"  [dim]user_id:[/]  [cyan]{user.user_id}[/]\n"
        f"  [dim]username:[/] [bold]{user.username}[/]\n"
        f"  [dim]plan:[/]     [yellow]{user.plan}[/]\n"
        f"  [dim]created:[/]  {user.created_at[:19]}\n\n"
        f"[bold]Next step:[/]\n"
        f"  python admin_cli.py issue-license {user.username} --plan {user.plan} --days 30",
        border_style="bright_green", box=box.ROUNDED,
    ))


def cmd_issue_license(args):
    _header(f"Issue License — {args.username}")

    user = auth.get_user_by_username(args.username)
    if user is None:
        console.print(f"[red]✖ No such user: {args.username}[/]")
        sys.exit(1)

    plan = args.plan or user.plan

    # Compute expiry
    expires_at = ""
    if args.days > 0:
        expires_at = (datetime.now(timezone.utc) + timedelta(days=args.days)).date().isoformat()

    # Symbol whitelist
    whitelist = []
    if args.symbols:
        whitelist = [s.strip() for s in args.symbols.split(",") if s.strip()]

    try:
        lic = auth.issue_license(
            user_id=user.user_id,
            plan=plan,
            expires_at=expires_at,
            symbol_whitelist=whitelist,
            max_positions=args.cap,
        )
    except Exception as e:
        console.print(f"[red]✖ Failed to issue license: {e}[/]")
        sys.exit(1)

    # Show summary
    console.print(Panel(
        f"[bright_green]✔ License issued[/]\n\n"
        f"  [dim]user:[/]      [bold]{user.username}[/] ({user.user_id})\n"
        f"  [dim]plan:[/]      [yellow]{lic.plan}[/]\n"
        f"  [dim]expires:[/]   [cyan]{lic.expires_at or 'perpetual'}[/]\n"
        f"  [dim]cap:[/]       {lic.max_positions} concurrent positions\n"
        f"  [dim]symbols:[/]   {', '.join(lic.symbol_whitelist) or '[italic]all[/]'}\n",
        border_style="bright_green", box=box.ROUNDED,
    ))

    console.print()
    console.print(Panel(
        Text(lic.license_key, style="bold bright_yellow", justify="center"),
        title="[bold]LICENSE KEY — send this to the user[/]",
        border_style="bright_yellow", box=box.DOUBLE,
    ))
    console.print()
    console.print("[dim]The key is bound to the first client that authenticates with it.[/]")
    console.print("[dim]Use `reset-hw` if the user changes machines.[/]")


def cmd_list_users(args):
    _header("Users")
    users = auth.list_users()
    if not users:
        console.print("[yellow]No users.[/]")
        return

    table = Table(box=box.SIMPLE_HEAVY, header_style="bold bright_white on grey23")
    table.add_column("user_id", style="cyan")
    table.add_column("username", style="bold white")
    table.add_column("plan", style="yellow")
    table.add_column("active", justify="center")
    table.add_column("created", style="dim")
    table.add_column("notes", style="dim")

    for u in users:
        table.add_row(
            u.user_id,
            u.username,
            u.plan,
            "[bright_green]✔[/]" if u.active else "[bright_red]✖[/]",
            u.created_at[:19],
            u.notes[:40],
        )
    console.print(table)

    # Show license counts
    console.print()
    for u in users:
        licenses = auth.list_licenses_for_user(u.user_id)
        active = sum(1 for l in licenses if not l.revoked)
        console.print(f"  [cyan]{u.username}[/]: {len(licenses)} license(s), "
                      f"{active} active")


def cmd_list_licenses(args):
    _header(f"Licenses — {args.username}")

    user = auth.get_user_by_username(args.username)
    if user is None:
        console.print(f"[red]✖ No such user: {args.username}[/]")
        sys.exit(1)

    licenses = auth.list_licenses_for_user(user.user_id)
    if not licenses:
        console.print(f"[yellow]No licenses for {args.username}.[/]")
        return

    table = Table(box=box.SIMPLE_HEAVY, header_style="bold bright_white on grey23")
    table.add_column("key", style="cyan")
    table.add_column("plan", style="yellow")
    table.add_column("expires", style="dim")
    table.add_column("revoked", justify="center")
    table.add_column("hw", style="dim")
    table.add_column("cap", justify="right")

    for lic in licenses:
        revoked_str = "[bright_red]yes[/]" if lic.revoked else "[bright_green]no[/]"
        hw_str = (lic.hw_fingerprint[:10] + "…") if lic.hw_fingerprint else "[dim]unbound[/]"
        table.add_row(
            _short_key(lic.license_key),
            lic.plan,
            lic.expires_at or "perpetual",
            revoked_str,
            hw_str,
            str(lic.max_positions),
        )
    console.print(table)


def cmd_show_license(args):
    _header("License Details")

    lic = auth.get_license(args.license)
    if lic is None:
        console.print(f"[red]✖ No such license.[/]")
        sys.exit(1)

    user = auth.get_user_by_id(lic.user_id)

    status_color = "bright_red" if lic.revoked else "bright_green"
    status_str = "REVOKED" if lic.revoked else "active"

    txt = Text()
    txt.append("key:        ", style="dim")
    txt.append(f"{lic.license_key}\n", style="bright_yellow")
    txt.append("user:       ", style="dim")
    txt.append(f"{user.username if user else '?'} ({lic.user_id})\n", style="white")
    txt.append("plan:       ", style="dim")
    txt.append(f"{lic.plan}\n", "yellow")
    txt.append("issued:     ", style="dim")
    txt.append(f"{lic.issued_at[:19]}\n", "white")
    txt.append("expires:    ", style="dim")
    txt.append(f"{lic.expires_at or 'perpetual'}\n", "cyan")
    txt.append("cap:        ", style="dim")
    txt.append(f"{lic.max_positions} positions\n", "white")
    txt.append("symbols:    ", style="dim")
    txt.append(f"{', '.join(lic.symbol_whitelist) or 'all'}\n", "white")
    txt.append("status:     ", style="dim")
    txt.append(f"{status_str}\n", status_color)
    txt.append("hw:         ", style="dim")
    txt.append(f"{lic.hw_fingerprint or 'unbound'}\n", "magenta")
    txt.append("activated:  ", style="dim")
    txt.append(f"{lic.activated_at[:19] if lic.activated_at else '—'}\n", "dim")

    console.print(Panel(txt, border_style=status_color, box=box.ROUNDED))


def cmd_revoke_license(args):
    _header("Revoke License")

    lic = auth.get_license(args.license)
    if lic is None:
        console.print(f"[red]✖ No such license.[/]")
        sys.exit(1)

    user = auth.get_user_by_id(lic.user_id)
    console.print(f"Revoking license for [bold]{user.username if user else '?'}[/]:")
    console.print(f"  [dim]{_short_key(lic.license_key, 40)}[/]")
    console.print()

    if not Confirm.ask("[bold red]Confirm revocation?[/]", default=False):
        console.print("[yellow]Cancelled.[/]")
        return

    if auth.revoke_license(args.license):
        console.print(f"[bright_green]✔ License revoked.[/]")
        console.print("[dim]The client will be rejected on next auth attempt.[/]")
    else:
        console.print("[red]✖ Revocation failed.[/]")


def cmd_reset_hw(args):
    _header("Reset Hardware Binding")

    lic = auth.get_license(args.license)
    if lic is None:
        console.print(f"[red]✖ No such license.[/]")
        sys.exit(1)

    if not lic.hw_fingerprint:
        console.print("[yellow]License has no hardware binding yet — nothing to reset.[/]")
        return

    user = auth.get_user_by_id(lic.user_id)
    console.print(f"Resetting HW binding for [bold]{user.username if user else '?'}[/]")
    console.print(f"  Current fingerprint: [magenta]{lic.hw_fingerprint}[/]")
    console.print()

    if not Confirm.ask("[bold yellow]Confirm reset?[/]", default=False):
        console.print("[yellow]Cancelled.[/]")
        return

    if auth.reset_hw_fingerprint(args.license):
        console.print(f"[bright_green]✔ Hardware binding cleared.[/]")
        console.print("[dim]The next auth attempt will bind to the new machine.[/]")
    else:
        console.print("[red]✖ Reset failed.[/]")


def cmd_disable_user(args):
    if auth.set_user_active(args.username, False):
        console.print(f"[bright_green]✔ User '{args.username}' disabled.[/]")
        console.print("[dim]All future auth attempts will be rejected.[/]")
    else:
        console.print(f"[red]✖ No such user: {args.username}[/]")


def cmd_enable_user(args):
    if auth.set_user_active(args.username, True):
        console.print(f"[bright_green]✔ User '{args.username}' enabled.[/]")
    else:
        console.print(f"[red]✖ No such user: {args.username}[/]")


# ============================================================
# CLI
# ============================================================
def main():
    p = argparse.ArgumentParser(
        prog="admin_cli",
        description="GenX Bridge — user and license management",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    # init
    sp = sub.add_parser("init", help="Initialize the auth DB")
    sp.set_defaults(func=cmd_init)

    # gen-secret
    sp = sub.add_parser("gen-secret", help="Generate a GENX_LICENSE_SECRET value")
    sp.set_defaults(func=cmd_gen_secret)

    # create-user
    sp = sub.add_parser("create-user", help="Create a new user")
    sp.add_argument("username")
    sp.add_argument("--plan", default="standard",
                    choices=["free", "standard", "pro"])
    sp.add_argument("--notes", default="")
    sp.set_defaults(func=cmd_create_user)

    # issue-license
    sp = sub.add_parser("issue-license", help="Issue a license for a user")
    sp.add_argument("username")
    sp.add_argument("--plan", default="",
                    choices=["", "free", "standard", "pro"])
    sp.add_argument("--days", type=int, default=30,
                    help="Days until expiry (0 = perpetual)")
    sp.add_argument("--cap", type=int, default=7,
                    help="Max concurrent positions")
    sp.add_argument("--symbols", default="",
                    help="Comma-separated symbol whitelist (empty = all)")
    sp.set_defaults(func=cmd_issue_license)

    # list-users
    sp = sub.add_parser("list-users", help="List all users")
    sp.set_defaults(func=cmd_list_users)

    # list-licenses
    sp = sub.add_parser("list-licenses", help="List licenses for a user")
    sp.add_argument("username")
    sp.set_defaults(func=cmd_list_licenses)

    # show-license
    sp = sub.add_parser("show-license", help="Show full details of a license")
    sp.add_argument("license")
    sp.set_defaults(func=cmd_show_license)

    # revoke-license
    sp = sub.add_parser("revoke-license", help="Revoke a license")
    sp.add_argument("license")
    sp.set_defaults(func=cmd_revoke_license)

    # reset-hw
    sp = sub.add_parser("reset-hw", help="Reset hardware binding on a license")
    sp.add_argument("license")
    sp.set_defaults(func=cmd_reset_hw)

    # disable-user
    sp = sub.add_parser("disable-user", help="Disable a user")
    sp.add_argument("username")
    sp.set_defaults(func=cmd_disable_user)

    # enable-user
    sp = sub.add_parser("enable-user", help="Enable a user")
    sp.add_argument("username")
    sp.set_defaults(func=cmd_enable_user)

    args = p.parse_args()
    try:
        args.func(args)
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled.[/]")
        sys.exit(130)


if __name__ == "__main__":
    main()