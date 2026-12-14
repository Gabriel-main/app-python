"""
Tests de _balance_error_msg (SettingsView) — gate de fondos reactivo.

Regresión: el formulario bloquea con saldo insuficiente (PAPER: capital
completo vs free; LIVE FUTURES: margen = monto ÷ leverage vs available).
Sin BalanceUpdateEvent aún → fail-open (None), la regla de montos y
Binance siguen siendo la autoridad.
"""
import pytest

from core.events import BalanceUpdateEvent
from ui.views.settings_view import SettingsView


def _view(
    amount="1000.0",
    trading_type="FUTURES",
    leverage=10,
    mode="PAPER",
    balance: BalanceUpdateEvent | None = None,
) -> SettingsView:
    view = SettingsView()
    view._params_section._amount_field.value = amount
    view._type_section._trading_type_dropdown.value = trading_type
    view._type_section._leverage_dropdown.value = str(leverage)
    view._mode_section._mode_dropdown.value = mode
    view._balance_ref = balance
    return view


def test_paper_insufficient_free_errors():
    view = _view(balance=BalanceUpdateEvent(
        asset="USDT", trading_type="SPOT", free=45.0,
    ))
    err = view._balance_error_msg()
    assert err is not None and "Saldo insuficiente" in err


def test_paper_sufficient_free_passes():
    view = _view(balance=BalanceUpdateEvent(
        asset="USDT", trading_type="SPOT", free=5000.0,
    ))
    assert view._balance_error_msg() is None


def test_live_futures_margin_short_errors():
    """1000 ÷ 10 = 100 de margen vs available 3 → bloqueado."""
    view = _view(
        mode="LIVE",
        balance=BalanceUpdateEvent(
            asset="USDT", trading_type="FUTURES",
            free=5000.0, available=3.0,
        ),
    )
    err = view._balance_error_msg()
    assert err is not None and "Margen insuficiente" in err


def test_live_futures_margin_covered_passes():
    view = _view(
        mode="LIVE",
        balance=BalanceUpdateEvent(
            asset="USDT", trading_type="FUTURES",
            free=5000.0, available=100.0,
        ),
    )
    assert view._balance_error_msg() is None


def test_unknown_balance_fails_open():
    view = _view(balance=None)
    assert view._balance_error_msg() is None


def test_switch_from_live_to_paper_uses_paper_balance(monkeypatch):
    """Cuando el sistema está en LIVE (con 0.0 de saldo real), seleccionar PAPER
    en el formulario debe usar el saldo simulado (paper_balance) y no bloquear."""
    from config.settings import settings
    monkeypatch.setattr(settings, "TRADING_MODE", "LIVE")
    view = _view(
        amount="10.0",
        mode="PAPER",
        balance=BalanceUpdateEvent(
            asset="USDT", trading_type="FUTURES", free=0.0, available=0.0,
        ),
    )
    assert view._balance_error_msg() is None


def test_live_futures_multi_assets_covered_passes():
    """En LIVE FUTURES Multi-Activos, valida margen contra available total USD."""
    view = _view(
        amount="50.0",
        trading_type="FUTURES",
        leverage=5,
        mode="LIVE",
        balance=BalanceUpdateEvent(
            asset="USDT",
            trading_type="FUTURES",
            free=16.09,
            available=14.0,
            multi_assets_mode=True,
            collateral_assets={"LDUSDT": 15.90, "USDC": 0.19},
        ),
    )
    assert view._balance_error_msg() is None


@pytest.mark.asyncio
async def test_settings_view_balance_error_event_fails_open(monkeypatch):
    """Un BalanceUpdateEvent con error no debe bloquear el formulario como 0.0."""
    from config.settings import settings
    monkeypatch.setattr(settings, "TRADE_CURRENCY", "USDT")
    monkeypatch.setattr(settings, "TRADING_TYPE", "FUTURES")

    view = _view(amount="50.0", trading_type="FUTURES", leverage=5, mode="LIVE")
    await view._on_balance_update(
        BalanceUpdateEvent(
            asset="USDT",
            trading_type="FUTURES",
            free=0.0,
            available=0.0,
            error="network failure",
        )
    )
    assert view._balance_ref is None
    assert view._balance_error_msg() is None


def test_stale_live_balance_in_paper_mode_uses_paper_balance(monkeypatch):
    """Un BalanceUpdateEvent(mode='LIVE', free=0.0) residual nunca debe bloquear PAPER."""
    from config.settings import settings
    monkeypatch.setattr(settings, "TRADING_MODE", "PAPER")
    view = _view(
        amount="70.0",
        trading_type="FUTURES",
        leverage=1,
        mode="PAPER",
        balance=BalanceUpdateEvent(
            asset="USDT",
            trading_type="FUTURES",
            free=0.0,
            available=0.0,
            mode="LIVE",
        ),
    )
    assert view._balance_error_msg() is None


def test_stale_paper_balance_in_live_mode_fails_open(monkeypatch):
    """Un BalanceUpdateEvent(mode='PAPER', free=10000) no debe usarse para LIVE."""
    from config.settings import settings
    monkeypatch.setattr(settings, "TRADING_MODE", "LIVE")
    view = _view(
        amount="999999.0",
        trading_type="FUTURES",
        leverage=1,
        mode="LIVE",
        balance=BalanceUpdateEvent(
            asset="USDT",
            trading_type="FUTURES",
            free=10000.0,
            available=10000.0,
            mode="PAPER",
        ),
    )
    # Fail-open (None), no compara contra 10,000 simulados
    assert view._balance_error_msg() is None


@pytest.mark.asyncio
async def test_settings_view_on_balance_update_ignores_other_mode(monkeypatch):
    """_on_balance_update descarta eventos cuyo mode != settings.TRADING_MODE."""
    from config.settings import settings
    monkeypatch.setattr(settings, "TRADING_MODE", "PAPER")
    monkeypatch.setattr(settings, "TRADE_CURRENCY", "USDT")
    monkeypatch.setattr(settings, "TRADING_TYPE", "FUTURES")

    view = _view(amount="70.0", trading_type="FUTURES", leverage=1, mode="PAPER")
    await view._on_balance_update(
        BalanceUpdateEvent(
            asset="USDT",
            trading_type="FUTURES",
            free=0.0,
            available=0.0,
            mode="LIVE",
        )
    )
    assert view._balance_ref is None
    assert view._balance_error_msg() is None
