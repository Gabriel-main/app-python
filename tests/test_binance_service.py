"""
Tests del ciclo de vida de BinanceService (T1.4).

Cubre: restarts concurrentes serializados por el lock (sin doble stream).
"""
import asyncio
from unittest.mock import patch

import pytest

from services.binance_service import BinanceService


async def _fake_reconnect(self, runner, publish_status: bool = True):
    """Runner infinito reemplazado en tests (sin red)."""
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        raise


async def _noop_async(self) -> None:
    return None


def _no_sync(self) -> None:
    return None


@pytest.mark.asyncio
async def test_concurrent_restarts_leave_single_stream_task():
    """Dos SettingsUpdatedEvent solapados no deben dejar dos streams vivos."""
    svc = BinanceService()

    with patch("services.binance_service.event_bus"), \
         patch.object(BinanceService, "_run_with_reconnect", _fake_reconnect), \
         patch.object(BinanceService, "_start_balance_loop", _no_sync), \
         patch.object(BinanceService, "_stop_balance_loop", _no_sync), \
         patch.object(BinanceService, "_start_user_stream", _no_sync), \
         patch.object(BinanceService, "_stop_user_stream", _noop_async):

        await asyncio.gather(svc.restart(), svc.restart(), svc.restart())

        alive = [
            t for t in asyncio.all_tasks()
            if t.get_name() == "binance_stream" and not t.done()
        ]
        assert len(alive) == 1, f"streams vivos: {len(alive)} (esperado 1)"
        assert svc._running is True

        await svc.stop()
        assert not [
            t for t in asyncio.all_tasks()
            if t.get_name() == "binance_stream" and not t.done()
        ]


@pytest.mark.asyncio
async def test_restart_lock_serializes_execution():
    """El lock garantiza que dos restarts nunca se superpongan."""
    svc = BinanceService()
    active = 0
    max_active = 0

    async def _tracked_reconnect(self, runner, publish_status: bool = True):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            active -= 1
            raise

    with patch("services.binance_service.event_bus"), \
         patch.object(BinanceService, "_run_with_reconnect", _tracked_reconnect), \
         patch.object(BinanceService, "_start_balance_loop", _no_sync), \
         patch.object(BinanceService, "_stop_balance_loop", _no_sync), \
         patch.object(BinanceService, "_start_user_stream", _no_sync), \
         patch.object(BinanceService, "_stop_user_stream", _noop_async):

        await asyncio.gather(svc.restart(), svc.restart())

        await svc.stop()

    # Solo un runner puede estar activo en cualquier momento
    assert max_active <= 1


# ---------------------------------------------------------------------------
# Balance event-driven (D1-A): OrderExecutedEvent → _refresh_balance
# ---------------------------------------------------------------------------
from unittest.mock import AsyncMock  # noqa: E402

import time  # noqa: E402

from core.events import BalanceUpdateEvent, OrderExecutedEvent  # noqa: E402


def _executed(order_id: str = "LIVE-1") -> OrderExecutedEvent:
    return OrderExecutedEvent(
        order_id=order_id, symbol="BTCUSDT", side="BUY",
        quantity=0.001, price=65000.0, mode="LIVE", order_type="MARKET",
    )


@pytest.mark.asyncio
async def test_on_order_executed_forces_balance_refresh_in_live():
    """En LIVE, una orden invalida la caché y publica saldo fresco."""
    svc = BinanceService()
    svc._balance_cache = BalanceUpdateEvent(asset="USDT", trading_type="SPOT", free=1.0)
    svc._balance_cache_time = time.time()

    fresh = BalanceUpdateEvent(asset="USDT", trading_type="SPOT", free=99.0)
    seen_cache: list = []

    async def _fake_get_balance(asset: str = "USDT"):
        seen_cache.append(svc._balance_cache)   # debe ser None (cache invalidada)
        return fresh

    with patch("services.binance_service.settings") as m, \
         patch("services.binance_service.event_bus") as bus:
        m.TRADING_MODE = "LIVE"
        with patch.object(svc, "get_balance", _fake_get_balance):
            await svc._on_order_executed(_executed())

    assert seen_cache == [None]                 # force=True invalidó la caché
    published = [c.args[0] for c in bus.publish.call_args_list]
    assert fresh in published


@pytest.mark.asyncio
async def test_on_order_executed_skips_refresh_in_paper():
    """En PAPER, PaperBalance ya publica — BinanceService no duplica."""
    svc = BinanceService()

    with patch("services.binance_service.settings") as m, \
         patch("services.binance_service.event_bus") as bus:
        m.TRADING_MODE = "PAPER"
        gb = AsyncMock()
        with patch.object(svc, "get_balance", gb):
            await svc._on_order_executed(_executed())

        gb.assert_not_awaited()
        bus.publish.assert_not_called()


# ---------------------------------------------------------------------------
# Futures Multi-Assets Mode + Error explícito + Push ACCOUNT_UPDATE
# ---------------------------------------------------------------------------

def test_parse_futures_account_multi_assets_mode():
    """En Multi-Assets Mode, usa totales USD y extrae desglose de colaterales."""
    account = {
        "multiAssetsMargin": True,
        "totalWalletBalance": "16.09320826",
        "availableBalance": "14.00000000",
        "totalCrossUnPnl": "0.25000000",
        "assets": [
            {"asset": "USDT", "walletBalance": "0.00000000", "availableBalance": "0.00000000"},
            {"asset": "LDUSDT", "walletBalance": "15.90320826", "availableBalance": "13.81000000"},
            {"asset": "USDC", "walletBalance": "0.19000000", "availableBalance": "0.19000000"},
        ],
    }
    ev = BinanceService._parse_futures_account(account, asset="USDT")
    assert ev.trading_type == "FUTURES"
    assert ev.asset == "USDT"
    assert ev.multi_assets_mode is True
    assert ev.free == pytest.approx(16.09320826)
    assert ev.available == pytest.approx(14.0)
    assert ev.unrealized_pnl == pytest.approx(0.25)
    assert ev.collateral_assets == {"LDUSDT": pytest.approx(15.90320826), "USDC": pytest.approx(0.19)}
    assert ev.error is None


def test_parse_futures_account_single_asset_mode():
    """En Single-Asset Mode, toma únicamente el activo configurado."""
    account = {
        "multiAssetsMargin": False,
        "totalWalletBalance": "999.0",
        "availableBalance": "999.0",
        "assets": [
            {"asset": "USDT", "walletBalance": "14.00000000", "availableBalance": "12.50000000", "crossUnPnl": "-0.5"},
            {"asset": "USDC", "walletBalance": "50.00000000", "availableBalance": "50.00000000"},
        ],
    }
    ev = BinanceService._parse_futures_account(account, asset="USDT")
    assert ev.multi_assets_mode is False
    assert ev.free == pytest.approx(14.0)
    assert ev.available == pytest.approx(12.5)
    assert ev.unrealized_pnl == pytest.approx(-0.5)
    assert ev.collateral_assets == {"USDT": pytest.approx(14.0)}


@pytest.mark.asyncio
async def test_get_balance_futures_returns_error_on_exception():
    """Si futures_account() falla, devuelve error explícito y no envenena caché previa."""
    svc = BinanceService()
    mock_client = AsyncMock()
    mock_client.futures_account.side_effect = RuntimeError("API permission denied")
    mock_client.close_connection = AsyncMock()

    with patch("services.binance_service.settings") as m, \
         patch("services.binance_client.create_client", AsyncMock(return_value=mock_client)):
        m.TRADING_MODE = "LIVE"
        m.TRADING_TYPE = "FUTURES"
        m.has_api_keys.return_value = True

        ev = await svc.get_balance(asset="USDT")

    assert ev.error == "API permission denied"
    assert ev.free == 0.0
    assert ev.available == 0.0
    assert svc._balance_cache is None


@pytest.mark.asyncio
async def test_schedule_balance_refresh_on_account_update():
    """ACCOUNT_UPDATE / outboundAccountPosition dispara refresh push y publica evento."""
    assert BinanceService._is_account_balance_event({"e": "ACCOUNT_UPDATE"}) is True
    assert BinanceService._is_account_balance_event({"e": "outboundAccountPosition"}) is True
    assert BinanceService._is_account_balance_event({"e": "ORDER_TRADE_UPDATE"}) is False

    svc = BinanceService()
    svc._running = True
    svc._balance_cache = BalanceUpdateEvent(asset="USDT", trading_type="FUTURES", free=0.0)
    svc._balance_cache_time = time.time()

    fresh = BalanceUpdateEvent(
        asset="USDT", trading_type="FUTURES", free=16.0, available=14.0,
        multi_assets_mode=True, collateral_assets={"LDUSDT": 16.0},
    )

    with patch("services.binance_service.settings") as m, \
         patch("services.binance_service.event_bus") as bus, \
         patch.object(svc, "get_balance", AsyncMock(return_value=fresh)):
        m.TRADE_CURRENCY = "USDT"
        svc._schedule_balance_refresh()
        assert svc._balance_cache is None
        assert svc._balance_refresh_task is not None
        await svc._balance_refresh_task

    bus.publish.assert_called_once_with(fresh)


def test_parse_wallet_balances_extracts_four_wallets():
    """Extrae Earn, Spot, Fondos (Funding) y Futuros desde wallet/balance."""
    raw = [
        {"walletName": "Spot", "balance": "2.5000"},
        {"walletName": "Funding", "balance": "5.0"},
        {"walletName": "USDⓈ-M Futures", "balance": "14.0"},
        {"walletName": "Earn", "balance": "18.3744"},
        {"walletName": "Options", "balance": "99.0"},
    ]
    parsed = BinanceService._parse_wallet_balances(raw)
    assert parsed == {
        "earn": pytest.approx(18.3744),
        "spot": pytest.approx(2.5),
        "funding": pytest.approx(5.0),
        "futures": pytest.approx(14.0),
    }


@pytest.mark.asyncio
async def test_get_balance_populates_four_wallets_and_snapshot_request():
    """get_balance() consulta las 4 billeteras y BalanceSnapshotRequestEvent responde."""
    svc = BinanceService()
    mock_client = AsyncMock()
    mock_client.futures_account.return_value = {
        "multiAssetsMargin": True,
        "totalWalletBalance": "14.0",
        "availableBalance": "14.0",
        "totalCrossUnPnl": "0.0",
        "assets": [{"asset": "LDUSDT", "walletBalance": "14.0"}],
    }
    mock_client._request_margin_api = AsyncMock(return_value=[
        {"walletName": "Earn", "balance": "18.37"},
        {"walletName": "Spot", "balance": "1.25"},
        {"walletName": "Funding", "balance": "3.50"},
        {"walletName": "USDⓈ-M Futures", "balance": "14.0"},
    ])
    mock_client.close_connection = AsyncMock()

    with patch("services.binance_service.settings") as m, \
         patch("services.binance_client.create_client", AsyncMock(return_value=mock_client)):
        m.TRADING_MODE = "LIVE"
        m.TRADING_TYPE = "FUTURES"
        m.BINANCE_TESTNET = False
        m.has_api_keys.return_value = True

        ev = await svc.get_balance(asset="USDT")

    assert ev.wallet_earn == pytest.approx(18.37)
    assert ev.wallet_spot == pytest.approx(1.25)
    assert ev.wallet_funding == pytest.approx(3.50)
    assert ev.wallet_futures == pytest.approx(14.0)
    assert ev.mode == "LIVE"

    from core.events import BalanceSnapshotRequestEvent
    with patch("services.binance_service.event_bus") as bus:
        await svc._on_balance_snapshot_request(BalanceSnapshotRequestEvent())
    bus.publish.assert_called_once_with(ev)


@pytest.mark.asyncio
async def test_get_balance_uses_earn_and_funding_fallbacks():
    """Si wallet/balance devuelve 0 o falla, consulta simple-earn y funding_wallet."""
    svc = BinanceService()
    mock_client = AsyncMock()
    mock_client.get_asset_balance.return_value = {"free": "1.00000000", "locked": "0.0"}

    async def _margin_api(method, path, signed, data=None):
        if path == "asset/wallet/balance":
            return [{"walletName": "Spot", "balance": "1.0"}]
        if path == "simple-earn/account":
            return {"totalAmountInUSDT": "16.44"}
        return {}

    mock_client._request_margin_api = AsyncMock(side_effect=_margin_api)
    mock_client.funding_wallet = AsyncMock(return_value=[{"asset": "USDT", "free": "2.5", "locked": "0", "freeze": "0"}])
    mock_client.close_connection = AsyncMock()

    with patch("services.binance_service.settings") as m, \
         patch("services.binance_client.create_client", AsyncMock(return_value=mock_client)):
        m.TRADING_MODE = "LIVE"
        m.TRADING_TYPE = "SPOT"
        m.BINANCE_TESTNET = False
        m.has_api_keys.return_value = True

        ev = await svc.get_balance(asset="USDT")

    assert ev.free == pytest.approx(1.0)
    assert ev.wallet_spot == pytest.approx(1.0)
    assert ev.wallet_earn == pytest.approx(16.44)
    assert ev.wallet_funding == pytest.approx(2.5)
    assert ev.mode == "LIVE"
