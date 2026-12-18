import asyncio
import importlib.util
import json
import pathlib
import unittest


MODULE_PATH = pathlib.Path(__file__).parents[1] / "bridge-runtime" / "bridge_client.py"
SPEC = importlib.util.spec_from_file_location("genx_desktop_bridge_client", MODULE_PATH)
bridge_client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bridge_client)


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send(self, value):
        self.sent.append(json.loads(value))


class BridgeClientTests(unittest.TestCase):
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
        self.assertEqual(message["password_hash"], config["passwordHash"])
        self.assertEqual(message["license"], config["license"])
        self.assertEqual(len(message["hw_fingerprint"]), 64)

    def test_all_trade_commands_are_previewed_and_rejected_without_execution(self):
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

                    def save_ack(self, signal_id, status, ticket=None, price=None, reason=None):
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
        self.assertEqual([event for event, _ in previews], ["signal_preview"])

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
