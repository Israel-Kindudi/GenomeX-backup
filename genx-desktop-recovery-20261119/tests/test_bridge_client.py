import asyncio
import importlib.util
import io
import json
import pathlib
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock


MODULE_PATH = pathlib.Path(__file__).parents[1] / "bridge-runtime" / "bridge_client.py"
SPEC = importlib.util.spec_from_file_location("genx_desktop_bridge_client", MODULE_PATH)
bridge_client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bridge_client)


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send(self, value):
        self.sent.append(json.loads(value))


class FakeExecutionState:
    def __init__(self):
        self.acks = []
        self.positions = []
        self.position_mapping = (789, "EURUSD", "GX1234567890")
        self.mirrored_positions = [
            ("123", 789, 789, "EURUSD", "GX1234567890", "BUY")
        ]
        self.exit_events = {}
        self.exit_scan = {}

    def reserve_signal(self, signal_id):
        return True

    def get_ack(self, signal_id):
        return None

    def get_position(self, master_ticket):
        return self.position_mapping

    def get_daily_start(self, account, equity):
        return 10_000.0

    def save_ack(
        self, signal_id, status, ticket=None, price=None, reason=None,
        volume=None, new_sl=None,
    ):
        self.acks.append((signal_id, status, ticket, price, reason, volume, new_sl))

    def save_position(
        self, master_ticket, client_ticket, symbol, tag, *, position_id=None, action=""
    ):
        self.positions.append(
            (master_ticket, client_ticket, symbol, tag, position_id, action)
        )

    def get_mirrored_positions(self):
        return self.mirrored_positions

    def queue_exit_event(self, event):
        if event["id"] in self.exit_events:
            return False
        self.exit_events[event["id"]] = event
        return True

    def exit_scan_start(self, account_key, fallback):
        return self.exit_scan.get(account_key, fallback)

    def advance_exit_scan(self, account_key, scanned_through):
        self.exit_scan[account_key] = scanned_through

    def pending_exit_events(self):
        return list(self.exit_events.values())

    def acknowledge_exit_event(self, event_id):
        self.exit_events.pop(event_id, None)


class FakeTradingTerminal:
    ACCOUNT_TRADE_MODE_DEMO = 0
    POSITION_TYPE_BUY = 0
    POSITION_TYPE_SELL = 1
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    ORDER_FILLING_IOC = 1
    TRADE_RETCODE_DONE = 10009

    def __init__(self, is_demo=True):
        self.trade_mode = 0 if is_demo else 1
        self.equity = 10_000.0
        self.requests = []

    def account_info(self):
        return type("Account", (), {
            "login": 123456,
            "server": "Demo-Server" if self.trade_mode == 0 else "Live-Server",
            "currency": "USD",
            "balance": 10_000.0,
            "equity": self.equity,
            "leverage": 100,
            "margin_free": 9_000.0,
            "margin_level": 0,
            "trade_mode": self.trade_mode,
        })()

    @staticmethod
    def terminal_info():
        return type("Terminal", (), {"connected": True, "trade_allowed": True})()

    @staticmethod
    def positions_get(*args, **kwargs):
        return ()

    @staticmethod
    def last_error():
        return (0, "ok")

    @staticmethod
    def symbol_select(symbol, selected):
        return True

    @staticmethod
    def symbol_info(symbol):
        return type("SymbolInfo", (), {
            "name": symbol,
            "point": 0.00001,
            "trade_tick_size": 0.00001,
            "trade_tick_value_loss": 1.0,
            "trade_tick_value": 1.0,
            "volume_step": 0.01,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "trade_stops_level": 0,
        })()

    @staticmethod
    def symbol_info_tick(symbol):
        return type("Tick", (), {"ask": 1.10000, "bid": 1.09998})()

    def order_send(self, request):
        self.requests.append(request)
        return type("OrderResult", (), {
            "retcode": self.TRADE_RETCODE_DONE,
            "order": 789,
            "price": request.get("price", 0.0),
            "comment": "done",
        })()


class FakeHistoryTerminal:
    DEAL_TYPE_BUY = 0
    DEAL_TYPE_SELL = 1
    DEAL_TYPE_BALANCE = 2
    DEAL_ENTRY_IN = 0
    DEAL_ENTRY_OUT = 1
    DEAL_ENTRY_INOUT = 2
    DEAL_ENTRY_OUT_BY = 3

    def __init__(self, deals):
        self.deals = deals

    def history_deals_get(self, _start, _end):
        return self.deals

    @staticmethod
    def positions_get():
        return ()

    @staticmethod
    def last_error():
        return (0, "ok")


class BridgeClientTests(unittest.TestCase):
    def test_client_state_migrates_existing_ack_table_and_persists_execution_details(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "bridge.db"
            connection = sqlite3.connect(path)
            connection.execute(
                "CREATE TABLE processed (signal_id TEXT PRIMARY KEY, status TEXT NOT NULL, "
                "ticket INTEGER, price REAL, reason TEXT)"
            )
            connection.execute(
                "CREATE TABLE mirrored_positions (master_ticket TEXT PRIMARY KEY, "
                "client_ticket INTEGER NOT NULL, symbol TEXT NOT NULL, tag TEXT NOT NULL)"
            )
            connection.commit()
            connection.close()

            state = bridge_client.ClientState(str(path))
            state.save_ack(
                "signal-1", "filled", 789, 1.1, volume=0.25, new_sl=1.09
            )
            self.assertEqual(
                state.get_ack("signal-1"),
                ("filled", 789, 1.1, None, 0.25, 1.09),
            )
            mirrored_columns = {
                row[1]
                for row in state.connection.execute("PRAGMA table_info(mirrored_positions)")
            }
            self.assertIn("position_id", mirrored_columns)
            self.assertIn("action", mirrored_columns)
            exit_event = {"id": "client-exit:123456:789", "type": "trade_exit"}
            self.assertTrue(state.queue_exit_event(exit_event))
            self.assertFalse(state.queue_exit_event(exit_event))
            self.assertEqual(state.pending_exit_events(), [exit_event])
            state.acknowledge_exit_event(exit_event["id"])
            self.assertEqual(state.pending_exit_events(), [])
            state.close()

    def test_master_ticket_uses_explicit_field_for_engine_order_ids(self):
        self.assertEqual(
            bridge_client.master_ticket_from_signal({
                "id": "ord_abc123",
                "master_ticket": 12345,
            }),
            "12345",
        )
        with self.assertRaisesRegex(ValueError, "invalid master position ticket"):
            bridge_client.master_ticket_from_signal({
                "id": "ord_abc123",
                "master_ticket": True,
            })

    def test_closed_mirrored_position_is_queued_once_with_exit_metadata(self):
        deal = SimpleNamespace(
            ticket=987,
            position_id=789,
            entry=1,
            type=1,
            symbol="EURUSD",
            volume=0.1,
            price=1.105,
            profit=5.0,
            commission=-0.2,
            swap=0.0,
            reason=1,
            time=1_800_000_000,
            time_msc=1_800_000_000_000,
        )

        class ExitHistoryTerminal(FakeHistoryTerminal):
            DEAL_REASON_SL = 0
            DEAL_REASON_TP = 1

        terminal = ExitHistoryTerminal([deal])
        state = FakeExecutionState()
        account = {"login": 123456, "server": "Demo-Server"}
        first_count = bridge_client.collect_mirrored_exit_events(
            terminal, state, account, now=datetime(2027, 1, 1, tzinfo=timezone.utc)
        )
        second_count = bridge_client.collect_mirrored_exit_events(
            terminal, state, account, now=datetime(2027, 1, 1, tzinfo=timezone.utc)
        )

        self.assertEqual(first_count, 1)
        self.assertEqual(second_count, 0)
        event = state.pending_exit_events()[0]
        self.assertEqual(event["id"], "client-exit:123456:987")
        self.assertEqual(event["master_ticket"], 123)
        self.assertEqual(event["action"], "BUY")
        self.assertEqual(event["reason"], "take_profit")
        self.assertEqual(event["profit"], 5.0)

    def test_server_exit_ack_removes_durable_client_outbox_event(self):
        state = FakeExecutionState()
        event_id = "client-exit:123456:987"
        state.queue_exit_event({"id": event_id, "type": "trade_exit"})

        asyncio.run(bridge_client.handle_server_message(
            FakeSocket(),
            FakeTradingTerminal(),
            state,
            {},
            {},
            {"type": "trade_exit_ack", "id": event_id},
            {},
            {},
        ))

        self.assertEqual(state.pending_exit_events(), [])

    def test_dependency_preflight_reports_the_missing_module_and_interpreter(self):
        output = io.StringIO()

        def import_module(name):
            if name == "MetaTrader5":
                return SimpleNamespace(__version__="5.0.test")
            raise ModuleNotFoundError("No module named 'websockets'")

        with mock.patch.object(
            bridge_client.importlib,
            "import_module",
            side_effect=import_module,
        ), redirect_stdout(output), self.assertRaisesRegex(
            RuntimeError,
            r"Required Python module 'websockets' is missing.*Install dependencies",
        ) as error:
            bridge_client.verify_bridge_dependencies()

        self.assertIn(bridge_client.sys.executable, str(error.exception))
        self.assertEqual(output.getvalue(), "")

    def test_dependency_preflight_reports_runtime_and_installed_versions(self):
        output = io.StringIO()
        modules = {
            "MetaTrader5": SimpleNamespace(__version__="5.0.test"),
            "websockets": SimpleNamespace(__version__="16.0.test"),
        }
        with mock.patch.object(
            bridge_client.importlib,
            "import_module",
            side_effect=lambda name: modules[name],
        ), redirect_stdout(output):
            bridge_client.verify_bridge_dependencies()

        event = json.loads(output.getvalue())
        self.assertEqual(event["event"], "runtime_diagnostics")
        self.assertEqual(event["python"], bridge_client.sys.executable)
        self.assertEqual(event["dependencies"], {
            "MetaTrader5": "5.0.test",
            "websockets": "16.0.test",
        })

    def test_default_mt5_initialization_uses_library_terminal_discovery(self):
        class FakeMT5:
            def __init__(self):
                self.initialize_calls = []

            def initialize(self, *args, **kwargs):
                self.initialize_calls.append((args, kwargs))
                return True

        terminal = FakeMT5()

        path = bridge_client.mt5_initialize(terminal, "")

        self.assertEqual(path, "")
        self.assertEqual(terminal.initialize_calls, [((), {})])

    def test_configured_bridge_endpoint_is_used_and_requires_tls(self):
        self.assertEqual(
            bridge_client.configured_bridge_url({
                "bridgeUrl": "wss://bridge.example.test/bridge/"
            }),
            "wss://bridge.example.test/bridge/",
        )
        with self.assertRaisesRegex(ValueError, "secure wss"):
            bridge_client.configured_bridge_url({
                "bridgeUrl": "ws://bridge.example.test/bridge/"
            })

    def test_auth_message_binds_detected_mt5_account(self):
        account = {
            "login": 123456,
            "server": "Demo-Server",
            "currency": "USD",
            "balance": 1000.0,
            "equity": 990.0,
            "leverage": 100,
            "margin_free": 900.0,
        }
        config = {
            "username": "client",
            "passwordHash": "a" * 64,
            "license": "GENX-issued-key",
        }

        message = bridge_client.make_auth(config, account)

        self.assertEqual(message["type"], "auth")
        self.assertEqual(message["mt5_account"], account["login"])
        self.assertEqual(message["username"], "")
        self.assertEqual(message["password_hash"], "")
        self.assertEqual(message["license"], config["license"])
        self.assertEqual(len(message["hw_fingerprint"]), 64)

    def test_client_heartbeat_reports_connected_account_and_auto_trading(self):
        account = bridge_client.account_snapshot(FakeTradingTerminal())
        heartbeat = bridge_client.make_client_heartbeat(
            account,
            {"auto_trading": True, "blocked": None},
            configured=True,
        )

        self.assertEqual(heartbeat["type"], "client_heartbeat")
        self.assertTrue(heartbeat["mt5_connected"])
        self.assertTrue(heartbeat["auto_trading"])
        self.assertTrue(heartbeat["configured"])
        self.assertEqual(heartbeat["mt5_account"], account["login"])
        self.assertEqual(heartbeat["mt5_server"], account["server"])
        self.assertTrue(heartbeat["is_demo"])
        self.assertEqual(heartbeat["equity"], account["equity"])

    def test_mt5_history_reconstructs_daily_curve_and_trade_metrics(self):
        def deal(day, ticket, position, kind, entry, profit=0, commission=0):
            timestamp = datetime(2026, 11, day, 12, tzinfo=timezone.utc)
            return SimpleNamespace(
                time=int(timestamp.timestamp()),
                time_msc=int(timestamp.timestamp() * 1000),
                ticket=ticket,
                position_id=position,
                type=kind,
                entry=entry,
                profit=profit,
                commission=commission,
                swap=0,
                fee=0,
            )

        terminal = FakeHistoryTerminal([
            deal(1, 1, 0, FakeHistoryTerminal.DEAL_TYPE_BALANCE, -1, 1000),
            deal(2, 2, 10, FakeHistoryTerminal.DEAL_TYPE_BUY, FakeHistoryTerminal.DEAL_ENTRY_IN, commission=-1),
            deal(2, 3, 10, FakeHistoryTerminal.DEAL_TYPE_SELL, FakeHistoryTerminal.DEAL_ENTRY_OUT, profit=101, commission=-1),
            deal(3, 4, 20, FakeHistoryTerminal.DEAL_TYPE_BUY, FakeHistoryTerminal.DEAL_ENTRY_IN, commission=-1),
            deal(3, 5, 20, FakeHistoryTerminal.DEAL_TYPE_SELL, FakeHistoryTerminal.DEAL_ENTRY_OUT, profit=-51, commission=-1),
        ])
        account = {"balance": 1046, "equity": 1046, "currency": "USD"}
        now = datetime(2026, 11, 21, 12, tzinfo=timezone.utc)

        result = bridge_client.build_client_analytics(terminal, account, now)

        self.assertEqual(result["source"], "mt5_history_deals")
        self.assertEqual(result["metrics"]["closed_trades"], 2)
        self.assertAlmostEqual(result["metrics"]["realized_pnl"], 46)
        self.assertAlmostEqual(result["metrics"]["profit_factor"], 99 / 53)
        self.assertAlmostEqual(result["metrics"]["expectancy"], 23)
        self.assertAlmostEqual(result["metrics"]["realized_rr"], 99 / 53)
        self.assertEqual(result["equity_points"][-1]["equity"], 1046)
        self.assertEqual(result["equity_points"][-1]["balance"], 1046)

    def test_mt5_history_excludes_later_deposits_from_performance_curve(self):
        def deal(day, ticket, position, kind, entry, profit=0):
            timestamp = datetime(2026, 11, day, 12, tzinfo=timezone.utc)
            return SimpleNamespace(
                time=int(timestamp.timestamp()),
                time_msc=int(timestamp.timestamp() * 1000),
                ticket=ticket,
                position_id=position,
                type=kind,
                entry=entry,
                profit=profit,
                commission=0,
                swap=0,
                fee=0,
            )

        terminal = FakeHistoryTerminal([
            deal(1, 1, 0, FakeHistoryTerminal.DEAL_TYPE_BALANCE, -1, 1000),
            deal(10, 2, 0, FakeHistoryTerminal.DEAL_TYPE_BALANCE, -1, 500),
            deal(11, 3, 10, FakeHistoryTerminal.DEAL_TYPE_BUY, FakeHistoryTerminal.DEAL_ENTRY_IN),
            deal(11, 4, 10, FakeHistoryTerminal.DEAL_TYPE_SELL, FakeHistoryTerminal.DEAL_ENTRY_OUT, 100),
        ])

        result = bridge_client.build_client_analytics(
            terminal,
            {"balance": 1600, "equity": 1600, "currency": "USD"},
            datetime(2026, 11, 12, 12, tzinfo=timezone.utc),
        )

        self.assertEqual(result["initial_capital"], 1000)
        self.assertEqual(result["equity_points"][-1]["equity"], 1100)
        self.assertEqual(result["equity_points"][-1]["balance"], 1600)
        self.assertEqual(result["metrics"]["realized_pnl"], 100)

    def test_server_config_sets_operator_risk_limits(self):
        async def run():
            state = {
                "configured": False,
                "symbols": set(),
                "max_positions": 0,
                "max_per_symbol": 0,
            }
            bridge_config = {
                "riskLimits": {
                    "maxRiskPerTradePct": 0.25,
                    "dailyLossStopPct": 1,
                }
            }
            terminal = FakeTradingTerminal()
            account = bridge_client.account_snapshot(terminal)
            await bridge_client.handle_server_message(
                FakeSocket(),
                terminal,
                FakeExecutionState(),
                account,
                bridge_config,
                {
                    "type": "config",
                    "symbols_allowed": ["EURUSD"],
                    "max_positions": 3,
                    "max_per_symbol": 1,
                    "risk_per_trade_pct": 0.5,
                    "daily_loss_stop_pct": 2.5,
                },
                state,
                {"auto_trading": False, "blocked": None},
            )
            return state

        state = asyncio.run(run())
        self.assertEqual(state["risk_per_trade_pct"], 0.5)
        self.assertEqual(state["daily_loss_stop_pct"], 2.5)
        self.assertTrue(state["configured"])

    def test_trade_commands_are_rejected_when_automatic_trading_is_off(self):
        state = {
            "symbols": {"EURUSD"},
            "max_positions": 3,
            "max_per_symbol": 1,
            "heartbeat_interval": 30,
        }
        commands = (
            {"type": "signal", "id": "open-1", "symbol": "EURUSD"},
            {"type": "close", "id": "close-1", "symbol": "EURUSD"},
            {"type": "sl_move", "id": "sl-1", "symbol": "EURUSD", "new_sl": 1.2},
        )

        async def run():
            socket = FakeSocket()
            previews = []
            original_emit = bridge_client.emit
            bridge_client.emit = lambda event, **details: previews.append((event, details))
            try:
                class FakeState:
                    def reserve_signal(self, signal_id):
                        return True

                    def get_ack(self, signal_id):
                        return None

                    def get_position(self, master_ticket):
                        return None

                    def save_ack(
                        self, signal_id, status, ticket=None, price=None, reason=None,
                        volume=None, new_sl=None,
                    ):
                        return None

                class FakeMT5:
                    pass

                runtime_state = FakeState()
                account = {"trade_allowed": True}
                bridge_config = {}
                config_state = {
                    "configured": True,
                    "symbols": {"EURUSD"},
                    "max_positions": 3,
                    "max_per_symbol": 1,
                    "risk_per_trade_pct": 0.1,
                    "daily_loss_stop_pct": 1,
                }
                control_state = {"auto_trading": False, "blocked": None}
                for command in commands:
                    await bridge_client.handle_server_message(
                        socket,
                        FakeMT5(),
                        runtime_state,
                        account,
                        bridge_config,
                        command,
                        config_state,
                        control_state,
                    )
            finally:
                bridge_client.emit = original_emit
            return socket.sent, previews

        acknowledgements, previews = asyncio.run(run())
        self.assertEqual(len(acknowledgements), len(commands))
        self.assertEqual([ack["status"] for ack in acknowledgements], ["rejected"] * 3)
        self.assertEqual(
            [ack["reason"] for ack in acknowledgements],
            [
                "automatic_trading_off",
                "no locally mirrored position matches the master ticket",
                "no locally mirrored position matches the master ticket",
            ],
        )
        self.assertEqual(
            [event for event, _ in previews],
            ["signal_preview", "ack", "ack", "ack"],
        )
        self.assertEqual(
            [details["status"] for event, details in previews if event == "ack"],
            ["rejected"] * 3,
        )

    def test_explicitly_enabled_demo_account_can_submit_risk_capped_order(self):
        async def run():
            socket = FakeSocket()
            state = FakeExecutionState()
            terminal = FakeTradingTerminal()
            account = bridge_client.account_snapshot(terminal)
            bridge_config = {
                "riskLimits": {
                    "maxOpenPositions": 3,
                    "maxRiskPerTradePct": 0.25,
                    "dailyLossStopPct": 1,
                }
            }
            config_state = {
                "configured": True,
                "symbols": {"EURUSD"},
                "max_positions": 3,
                "max_per_symbol": 1,
                "risk_per_trade_pct": 0.1,
                "daily_loss_stop_pct": 1,
            }
            control_state = {
                "auto_trading": True,
                "blocked": None,
            }
            message = {
                "type": "signal",
                "id": "ord_entry-1",
                "master_ticket": 123,
                "symbol": "EURUSD",
                "action": "BUY",
                "sl_points": 10,
                "tp_points": 20,
                "risk_pct": 0.5,
            }
            await bridge_client.execute_open(
                socket, terminal, state, account, message, bridge_config, config_state, control_state
            )
            return terminal, state, socket

        terminal, state, socket = asyncio.run(run())
        self.assertEqual(len(terminal.requests), 1)
        self.assertEqual(terminal.requests[0]["symbol"], "EURUSD")
        self.assertEqual(terminal.requests[0]["volume"], 1.0)
        self.assertEqual(socket.sent[-1]["status"], "filled")
        self.assertEqual(socket.sent[-1]["volume"], 1.0)
        self.assertEqual(state.positions[-1][0], "123")
        self.assertEqual(state.positions[-1][5], "BUY")
        self.assertEqual(state.acks[-1][1], "filled")

    def test_live_account_is_rejected_regardless_of_confirmation(self):
        async def run():
            socket = FakeSocket()
            state = FakeExecutionState()
            terminal = FakeTradingTerminal(is_demo=False)
            account = bridge_client.account_snapshot(terminal)
            config = {
                "riskLimits": {
                    "maxOpenPositions": 3,
                    "maxRiskPerTradePct": 0.25,
                    "dailyLossStopPct": 1,
                }
            }
            config_state = {
                "configured": True,
                "symbols": {"EURUSD"},
                "max_positions": 3,
                "max_per_symbol": 1,
            }
            control_state = {
                "auto_trading": True,
                "live_confirmed": False,
                "blocked": None,
            }
            message = {
                "type": "signal",
                "id": "master:123:entry-live",
                "symbol": "EURUSD",
                "action": "BUY",
                "sl_points": 10,
                "risk_pct": 0.25,
            }
            await bridge_client.execute_open(
                socket, terminal, state, account, message, config, config_state, control_state
            )
            return terminal, state, socket, control_state

        terminal, state, socket, control_state = asyncio.run(run())
        self.assertEqual(terminal.requests, [])
        self.assertEqual(socket.sent[-1]["status"], "rejected")
        self.assertIn("demo-only", socket.sent[-1]["reason"])
        self.assertFalse(control_state["auto_trading"])
        self.assertEqual(state.acks[-1][1], "rejected")

    def test_confirmed_live_account_order_is_still_rejected(self):
        async def run():
            socket = FakeSocket()
            state = FakeExecutionState()
            terminal = FakeTradingTerminal(is_demo=False)
            account = bridge_client.account_snapshot(terminal)
            config = {
                "riskLimits": {
                    "maxOpenPositions": 3,
                    "maxRiskPerTradePct": 0.25,
                    "dailyLossStopPct": 1,
                }
            }
            config_state = {
                "configured": True,
                "symbols": {"EURUSD"},
                "max_positions": 3,
                "max_per_symbol": 1,
            }
            control_state = {"auto_trading": True, "live_confirmed": True, "blocked": None}
            message = {
                "type": "signal",
                "id": "master:123:entry-live-confirmed",
                "symbol": "EURUSD",
                "action": "BUY",
                "sl_points": 10,
                "risk_pct": 0.5,
            }
            await bridge_client.execute_open(
                socket, terminal, state, account, message, config, config_state, control_state
            )
            return terminal, state, socket

        terminal, state, socket = asyncio.run(run())
        self.assertEqual(terminal.requests, [])
        self.assertEqual(socket.sent[-1]["status"], "rejected")
        self.assertIn("demo-only", socket.sent[-1]["reason"])
        self.assertEqual(state.acks[-1][1], "rejected")

    def test_live_account_cannot_enable_automation(self):
        terminal = FakeTradingTerminal(is_demo=False)
        account = bridge_client.account_snapshot(terminal)
        control_state = {"auto_trading": False, "blocked": None, "blocked_day": None}
        stop_event = asyncio.Event()
        command = json.dumps({
            "command": "auto_trading",
            "enabled": True,
            "confirmed_live": False,
        }) + "\n"
        original_stdin = bridge_client.sys.stdin
        bridge_client.sys.stdin = io.StringIO(command)
        events = []
        original_emit = bridge_client.emit
        bridge_client.emit = lambda event, **details: events.append((event, details))

        async def run():
            await asyncio.wait_for(
                bridge_client.read_commands(stop_event, control_state, terminal, account),
                timeout=2,
            )

        try:
            asyncio.run(run())
        finally:
            bridge_client.sys.stdin = original_stdin
            bridge_client.emit = original_emit

        self.assertFalse(control_state["auto_trading"])
        self.assertIn("demo-only", control_state["blocked"])
        self.assertEqual(events[-1][0], "auto_trading")
        self.assertFalse(events[-1][1]["enabled"])

    def test_live_account_cannot_enable_even_with_confirmation(self):
        terminal = FakeTradingTerminal(is_demo=False)
        account = bridge_client.account_snapshot(terminal)
        control_state = {
            "auto_trading": False,
            "live_confirmed": False,
            "blocked": None,
            "blocked_day": None,
        }
        stop_event = asyncio.Event()
        command = json.dumps({
            "command": "auto_trading",
            "enabled": True,
            "confirmed_live": True,
        }) + "\n"
        original_stdin = bridge_client.sys.stdin
        bridge_client.sys.stdin = io.StringIO(command)
        events = []
        original_emit = bridge_client.emit
        bridge_client.emit = lambda event, **details: events.append((event, details))

        async def run():
            await asyncio.wait_for(
                bridge_client.read_commands(stop_event, control_state, terminal, account),
                timeout=2,
            )

        try:
            asyncio.run(run())
        finally:
            bridge_client.sys.stdin = original_stdin
            bridge_client.emit = original_emit

        self.assertFalse(control_state["auto_trading"])
        self.assertFalse(control_state["live_confirmed"])
        self.assertEqual(events[-1][0], "auto_trading")
        self.assertFalse(events[-1][1]["enabled"])

    def test_live_account_position_management_is_disabled(self):
        async def run():
            socket = FakeSocket()
            state = FakeExecutionState()
            terminal = FakeTradingTerminal(is_demo=False)
            account = bridge_client.account_snapshot(terminal)
            message = {
                "type": "close",
                "id": "master:123:close-live",
                "position_ticket": 123,
            }
            await bridge_client.execute_position_command(
                socket, terminal, state, account, message, "close", {"live_confirmed": True}
            )
            return terminal, state, socket

        terminal, state, socket = asyncio.run(run())
        self.assertEqual(terminal.requests, [])
        self.assertEqual(socket.sent[-1]["status"], "rejected")
        self.assertIn("demo-only", socket.sent[-1]["reason"])
        self.assertEqual(state.acks[-1][1], "rejected")

    def test_confirmed_live_account_cannot_update_mirrored_position(self):
        async def run():
            socket = FakeSocket()
            state = FakeExecutionState()
            terminal = FakeTradingTerminal(is_demo=False)
            position = type("Position", (), {
                "ticket": 789,
                "symbol": "EURUSD",
                "comment": "GX1234567890",
                "volume": 0.1,
                "type": terminal.POSITION_TYPE_BUY,
                "price_open": 1.09,
                "price_current": 1.1,
                "sl": 1.08,
                "tp": 1.12,
                "profit": 1.0,
            })()
            terminal.positions_get = lambda **kwargs: (position,)
            account = bridge_client.account_snapshot(terminal)
            message = {
                "type": "sl_move",
                "id": "master:123:sl-live-confirmed",
                "position_ticket": 123,
                "new_sl": 1.099,
            }
            await bridge_client.execute_position_command(
                socket, terminal, state, account, message, "sl_move", {"live_confirmed": True}
            )
            return terminal, state, socket

        terminal, state, socket = asyncio.run(run())
        self.assertEqual(terminal.requests, [])
        self.assertEqual(socket.sent[-1]["status"], "rejected")
        self.assertIn("demo-only", socket.sent[-1]["reason"])
        self.assertEqual(state.acks[-1][1], "rejected")

    def test_daily_loss_stop_disables_new_order_submission(self):
        async def run():
            socket = FakeSocket()
            state = FakeExecutionState()
            terminal = FakeTradingTerminal()
            terminal.equity = 9_890.0
            account = bridge_client.account_snapshot(terminal)
            config = {
                "riskLimits": {
                    "maxOpenPositions": 3,
                    "maxRiskPerTradePct": 0.25,
                    "dailyLossStopPct": 1,
                }
            }
            config_state = {
                "configured": True,
                "symbols": {"EURUSD"},
                "max_positions": 3,
                "max_per_symbol": 1,
            }
            control_state = {
                "auto_trading": True,
                "blocked": None,
                "blocked_day": None,
            }
            message = {
                "type": "signal",
                "id": "master:123:entry-daily-stop",
                "symbol": "EURUSD",
                "action": "BUY",
                "sl_points": 10,
                "risk_pct": 0.25,
            }
            await bridge_client.execute_open(
                socket, terminal, state, account, message, config, config_state, control_state
            )
            return terminal, socket, control_state

        terminal, socket, control_state = asyncio.run(run())
        self.assertEqual(terminal.requests, [])
        self.assertEqual(socket.sent[-1]["status"], "rejected")
        self.assertFalse(control_state["auto_trading"])
        self.assertIsNotNone(control_state["blocked_day"])

    def test_device_override_can_turn_off_daily_loss_stop(self):
        async def run():
            socket = FakeSocket()
            state = FakeExecutionState()
            terminal = FakeTradingTerminal()
            terminal.equity = 9_410.0
            account = bridge_client.account_snapshot(terminal)
            config = {
                "dailyLossStopOverridePct": 0,
                "riskLimits": {
                    "maxOpenPositions": 3,
                    "maxRiskPerTradePct": 0.25,
                    "dailyLossStopPct": 1,
                },
            }
            config_state = {
                "configured": False,
                "symbols": set(),
                "max_positions": 0,
                "max_per_symbol": 0,
            }
            control_state = {
                "auto_trading": True,
                "blocked": None,
                "blocked_day": None,
            }
            await bridge_client.handle_server_message(
                socket,
                terminal,
                state,
                account,
                config,
                {
                    "type": "config",
                    "symbols_allowed": ["EURUSD"],
                    "max_positions": 3,
                    "max_per_symbol": 1,
                    "risk_per_trade_pct": 0.25,
                    "daily_loss_stop_pct": 1,
                },
                config_state,
                control_state,
            )
            await bridge_client.execute_open(
                socket,
                terminal,
                state,
                account,
                {
                    "type": "signal",
                    "id": "master:123:entry-stop-disabled",
                    "symbol": "EURUSD",
                    "action": "BUY",
                    "sl_points": 10,
                    "tp_points": 20,
                    "risk_pct": 0.25,
                },
                config,
                config_state,
                control_state,
            )
            return terminal, socket, config_state, control_state

        terminal, socket, config_state, control_state = asyncio.run(run())
        self.assertEqual(config_state["daily_loss_stop_pct"], 0)
        self.assertEqual(len(terminal.requests), 1)
        self.assertEqual(socket.sent[-1]["status"], "filled")
        self.assertTrue(control_state["auto_trading"])
        self.assertIsNone(control_state["blocked"])

    def test_account_binding_change_disconnects(self):
        class FakeMT5:
            ACCOUNT_TRADE_MODE_DEMO = 0

            @staticmethod
            def account_info():
                return type("Account", (), {
                    "login": 222,
                    "server": "Other-Server",
                    "currency": "USD",
                    "balance": 1000,
                    "equity": 1000,
                    "leverage": 100,
                    "margin_free": 1000,
                    "margin_level": 0,
                    "trade_mode": 0,
                })()

            @staticmethod
            def terminal_info():
                return type("Terminal", (), {"connected": True, "trade_allowed": True})()

            @staticmethod
            def positions_get(*args, **kwargs):
                return ()

        expected = {"login": 111, "server": "Demo-Server"}
        with self.assertRaisesRegex(RuntimeError, "account changed"):
            bridge_client.verify_bound_account(FakeMT5(), expected)


if __name__ == "__main__":
    unittest.main()
