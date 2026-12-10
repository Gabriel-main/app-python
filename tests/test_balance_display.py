"""
Tests para BalanceDisplay — Strategy pattern de balance.
"""
from unittest.mock import MagicMock, patch

import pytest

from core.events import BalanceUpdateEvent
from ui.components.balance_card import BalanceCard
from ui.components.balance_display import (
    format_amount,
    format_collateral_summary,
    get_strategy,
    SpotBalanceDisplay,
    FuturesBalanceDisplay,
    MarginBalanceDisplay,
)


def test_format_large_amount():
    assert format_amount(1234.56) == "$1,234.56"


def test_format_medium_amount():
    assert format_amount(1.2345) == "$1.2345"


def test_format_small_amount():
    assert format_amount(0.001234) == "$0.001234"


def test_format_exact_1000():
    assert format_amount(1000.0) == "$1,000.00"


def test_format_exact_1():
    assert format_amount(1.0) == "$1.0000"


def test_format_zero():
    assert format_amount(0.0) == "$0.000000"


def test_spot_labels():
    s = SpotBalanceDisplay()
    assert s.get_labels() == ("Disponible", "Bloqueado", None)


def test_spot_values():
    s = SpotBalanceDisplay()
    event = MagicMock()
    event.free = 1000.50
    event.locked = 200.25
    v1, v2, v3 = s.format_values(event)
    assert v1 == "$1,000.50"
    assert v2 == "$200.2500"
    assert v3 is None


def test_futures_labels():
    s = FuturesBalanceDisplay()
    assert s.get_labels() == ("Wallet", "Disponible", "PnL No Real.")


def test_futures_values_with_pnl():
    s = FuturesBalanceDisplay()
    event = MagicMock()
    event.free = 5000.0
    event.available = 3000.0
    event.unrealized_pnl = 150.75
    v1, v2, v3 = s.format_values(event)
    assert v1 == "$5,000.00"
    assert v2 == "$3,000.00"
    assert v3 == "+$150.7500"


def test_futures_values_no_pnl():
    s = FuturesBalanceDisplay()
    event = MagicMock()
    event.free = 5000.0
    event.available = 3000.0
    event.unrealized_pnl = 0.0
    _, _, v3 = s.format_values(event)
    assert v3 is None


def test_futures_values_negative_pnl():
    s = FuturesBalanceDisplay()
    event = MagicMock()
    event.free = 5000.0
    event.available = 3000.0
    event.unrealized_pnl = -100.0
    _, _, v3 = s.format_values(event)
    assert v3 == "-$100.0000"


def test_margin_labels():
    s = MarginBalanceDisplay()
    assert s.get_labels() == ("Net Asset", "Prestado", "Interés")


def test_margin_values_with_interest():
    s = MarginBalanceDisplay()
    event = MagicMock()
    event.free = 2000.0
    event.borrowed = 1000.0
    event.interest = 25.50
    v1, v2, v3 = s.format_values(event)
    assert v1 == "$2,000.00"
    assert v2 == "$1,000.00"
    assert v3 == "$25.5000"


def test_margin_values_no_interest():
    s = MarginBalanceDisplay()
    event = MagicMock()
    event.free = 2000.0
    event.borrowed = 1000.0
    event.interest = 0.0
    _, _, v3 = s.format_values(event)
    assert v3 is None


def test_get_strategy_spot():
    assert isinstance(get_strategy("SPOT"), SpotBalanceDisplay)


def test_get_strategy_futures():
    assert isinstance(get_strategy("FUTURES"), FuturesBalanceDisplay)


def test_get_strategy_margin():
    assert isinstance(get_strategy("MARGIN"), MarginBalanceDisplay)


def test_get_strategy_unknown_returns_spot():
    assert isinstance(get_strategy("UNKNOWN"), SpotBalanceDisplay)


def test_format_collateral_summary_multi_assets():
    ev = BalanceUpdateEvent(
        asset="USDT",
        trading_type="FUTURES",
        free=16.09,
        available=14.0,
        multi_assets_mode=True,
        collateral_assets={"USDC": 0.19, "LDUSDT": 15.9032},
    )
    summary = format_collateral_summary(ev)
    assert summary == "Colateral: 15.9032 LDUSDT · 0.1900 USDC"


def test_format_collateral_summary_empty_multi():
    ev = BalanceUpdateEvent(
        asset="USDT",
        trading_type="FUTURES",
        free=0.0,
        available=0.0,
        multi_assets_mode=True,
        collateral_assets={},
    )
    assert format_collateral_summary(ev) == "Multi-Activos activo (sin colateral en Futures)"


def test_format_collateral_summary_single_asset_none():
    ev = BalanceUpdateEvent(
        asset="USDT",
        trading_type="FUTURES",
        free=14.0,
        available=14.0,
        multi_assets_mode=False,
        collateral_assets={"USDT": 14.0},
    )
    assert format_collateral_summary(ev) is None


@pytest.mark.asyncio
async def test_balance_card_mi_dinero_four_wallets_and_error_state():
    with patch("ui.components.balance_card.settings") as m, \
         patch("ui.components.balance_card.update_batcher") as batcher, \
         patch("ui.components.balance_card.event_bus") as bus:
        m.TRADING_TYPE = "FUTURES"
        card = BalanceCard()

        # Título exacto "💰 Mi dinero"
        header_title = card.content.controls[0].controls[0]
        assert header_title.value == "💰 Mi dinero"

        card.did_mount()
        from core.events import BalanceSnapshotRequestEvent
        assert any(isinstance(c.args[0], BalanceSnapshotRequestEvent) for c in bus.publish.call_args_list)

        ev = BalanceUpdateEvent(
            asset="USDT",
            trading_type="FUTURES",
            free=16.09,
            available=14.0,
            unrealized_pnl=0.5,
            multi_assets_mode=True,
            collateral_assets={"LDUSDT": 15.9, "USDC": 0.19},
            wallet_earn=18.37,
            wallet_spot=1.25,
            wallet_funding=3.50,
            wallet_futures=16.09,
        )
        await card._on_balance_update(ev)
        assert card._multi_badge.visible is True
        assert card._collateral_text.visible is True
        assert "LDUSDT" in card._collateral_text.value
        assert card._wallet_tiles["earn"]["value"].value == "$18.3700"
        assert card._wallet_tiles["spot"]["value"].value == "$1.2500"
        assert card._wallet_tiles["funding"]["value"].value == "$3.5000"
        assert card._wallet_tiles["futures"]["value"].value == "$16.0900"
        assert "Disp: $14.0000" in card._wallet_tiles["futures"]["detail"].value
        assert "PnL: +$0.500000" in card._wallet_tiles["futures"]["detail"].value
        assert card._total_text.value == "Total: $39.2100"

        err_ev = BalanceUpdateEvent(
            asset="USDT",
            trading_type="FUTURES",
            free=0.0,
            available=0.0,
            error="timeout",
        )
        await card._on_balance_update(err_ev)
        assert card._multi_badge.visible is False
        assert card._collateral_text.visible is False
        assert all(t["value"].value == "---" for t in card._wallet_tiles.values())
        assert card._total_text.value == "Total: ---"
        assert card._time_text.value == "Error al consultar saldo"
        assert batcher.mark_dirty.call_count == 2


@pytest.mark.asyncio
async def test_balance_card_spot_locked_detail():
    """En SPOT con saldo bloqueado, muestra el detalle Bloq en la celda Spot."""
    with patch("ui.components.balance_card.settings") as m, \
         patch("ui.components.balance_card.update_batcher"):
        m.TRADING_TYPE = "SPOT"
        card = BalanceCard()
        await card._on_balance_update(
            BalanceUpdateEvent(
                asset="USDT",
                trading_type="SPOT",
                free=24.0,
                locked=1.5,
                wallet_earn=18.0,
                wallet_spot=25.5,
                wallet_funding=0.0,
                wallet_futures=0.0,
            )
        )
        assert card._wallet_tiles["spot"]["value"].value == "$25.5000"
        assert card._wallet_tiles["spot"]["detail"].visible is True
        assert card._wallet_tiles["spot"]["detail"].value == "Bloq: $1.5000"
        assert card._total_text.value == "Total: $43.5000"
