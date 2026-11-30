"""
Tests para SettingsSections — Secciones del formulario de configuración.
"""
import flet as ft
import pytest
from unittest.mock import patch, MagicMock

from ui.components.settings_sections import (
    SettingsFormData,
    TradingModeSection,
    TradingTypeSection,
    OperationParamsSection,
    ConfirmDialogHelper,
    LIMIT_PRICE_MAX_DEVIATION_PCT,
    validate_amount,
    validate_limit_price,
    validate_stop_loss,
    validate_timeframe,
)


def test_settings_form_data_creation():
    form = SettingsFormData(
        symbol="BTCUSDT", mode="PAPER", trading_type="SPOT",
        leverage=1, order_type="MARKET", limit_price=0.0,
        amount=10.0, currency="USDT",
        sl=1.01, sl_type="PERCENT", timeframe=1, tf_unit="MINUTES",
    )
    assert form.symbol == "BTCUSDT"
    assert form.mode == "PAPER"
    assert form.leverage == 1


def test_settings_form_data_immutable():
    form = SettingsFormData(
        symbol="BTCUSDT", mode="PAPER", trading_type="SPOT",
        leverage=1, order_type="MARKET", limit_price=0.0,
        amount=10.0, currency="USDT",
        sl=1.01, sl_type="PERCENT", timeframe=1, tf_unit="MINUTES",
    )
    try:
        form.symbol = "ETHUSDT"
        assert False, "Should be immutable"
    except AttributeError:
        pass


def test_mode_section_initial():
    section = TradingModeSection()
    assert section.get_mode() == "PAPER"


def test_type_section_initial():
    section = TradingTypeSection()
    assert section.get_trading_type() == "SPOT"
    assert section.get_leverage() == 1
    assert section.get_order_type() == "MARKET"


def test_type_section_get_limit_price():
    section = TradingTypeSection()
    price = section.get_limit_price()
    assert isinstance(price, float)


# ---------------------------------------------------------------------------
# set_max_leverage — dropdown dinámico según máximo de Binance
# ---------------------------------------------------------------------------
def test_set_max_leverage_150():
    """max=150 → todas las opciones disponibles."""
    section = TradingTypeSection()
    section.set_max_leverage(150)
    keys = [int(o.key) for o in section._leverage_dropdown.options]
    assert keys == [1, 2, 3, 5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 125, 150]


def test_set_max_leverage_125():
    """max=125 → sin 150."""
    section = TradingTypeSection()
    section.set_max_leverage(125)
    keys = [int(o.key) for o in section._leverage_dropdown.options]
    assert 150 not in keys
    assert 125 in keys
    assert keys[-1] == 125


def test_set_max_leverage_50():
    """max=50 → recorta en 50."""
    section = TradingTypeSection()
    section.set_max_leverage(50)
    keys = [int(o.key) for o in section._leverage_dropdown.options]
    assert keys == [1, 2, 3, 5, 10, 15, 20, 25, 30, 40, 50]


def test_set_max_leverage_clamps_current_value():
    """Si el valor actual supera el nuevo max, baja al mayor permitido."""
    section = TradingTypeSection()
    section.set_max_leverage(150)
    section._leverage_dropdown.value = "150"
    section.set_max_leverage(50)
    assert int(section._leverage_dropdown.value) == 50


def test_set_max_leverage_label_visible_futures():
    """En FUTURES muestra label con el máximo."""
    section = TradingTypeSection()
    section._trading_type_dropdown.value = "FUTURES"
    section.set_max_leverage(125)
    assert section._max_lev_label.visible is True
    assert "125" in section._max_lev_label.value


def test_set_max_leverage_label_hidden_spot():
    """En SPOT oculta el label."""
    section = TradingTypeSection()
    section._trading_type_dropdown.value = "SPOT"
    section.set_max_leverage(125)
    assert section._max_lev_label.visible is False


# ---------------------------------------------------------------------------
# Menú con 5 ítems visibles + scroll (menu_height)
# ---------------------------------------------------------------------------
def test_menu_height_initial_caps_at_visible():
    """Init con 7 opciones (<=20x) → altura = 5 * 44 (muestra 5, scrollea)."""
    section = TradingTypeSection()
    assert len(section._leverage_dropdown.options) == 7
    assert section._leverage_dropdown.menu_height == 5 * 44


def test_menu_height_150():
    """15 opciones (max=150) → sigue siendo 5 ítems visibles."""
    section = TradingTypeSection()
    section.set_max_leverage(150)
    assert len(section._leverage_dropdown.options) == 15
    assert section._leverage_dropdown.menu_height == 5 * 44


def test_menu_height_small_list_no_padding():
    """Pocas opciones → altura exacta del contenido, sin espacio vacío."""
    section = TradingTypeSection()
    section.set_max_leverage(3)  # [1, 2, 3]
    assert len(section._leverage_dropdown.options) == 3
    assert section._leverage_dropdown.menu_height == 3 * 44


def test_options_have_fixed_height_content():
    """Cada opción lleva un ítem de altura fija (hace exacta la cuenta de 5)."""
    from ui.components.settings_sections import _LEVERAGE_ITEM_H
    section = TradingTypeSection()
    section.set_max_leverage(150)
    for opt in section._leverage_dropdown.options:
        assert opt.content is not None
        assert opt.content.height == _LEVERAGE_ITEM_H
        # Conserva text para que el campo colapsado muestre el valor
        assert opt.text == f"{opt.key}x"


def test_params_section_initial():
    section = OperationParamsSection()
    assert section.get_symbol() == "BTCUSDT"
    assert section.get_amount() == 10.0
    assert section.get_currency() == "USDT"
    assert section.get_sl() == 1.01
    assert section.get_sl_type() == "PERCENT"
    assert section.get_timeframe() == 1
    assert section.get_tf_unit() == "MINUTES"


def test_confirm_dialog_builds_changes():
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.TRADING_SYMBOL = "BTCUSDT"
        mock_settings.TRADING_MODE = "PAPER"
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        mock_settings.ORDER_TYPE = "MARKET"
        mock_settings.LIMIT_PRICE = 0.0
        mock_settings.TRADE_AMOUNT = 10.0
        mock_settings.TRADE_CURRENCY = "USDT"
        mock_settings.STOP_LOSS = 1.01
        mock_settings.STOP_LOSS_TYPE = "PERCENT"
        mock_settings.TIMEFRAME = 1
        mock_settings.TIMEFRAME_UNIT = "MINUTES"

        form = SettingsFormData(
            symbol="ETHUSDT", mode="LIVE", trading_type="FUTURES",
            leverage=5, order_type="LIMIT", limit_price=3500.0,
            amount=50.0, currency="USDC",
            sl=1.05, sl_type="USDT", timeframe=5, tf_unit="HOURS",
        )
        changes = ConfirmDialogHelper.build_changes_summary(form)
        assert len(changes) > 0
        assert any("Símbolo" in c for c in changes)
        assert any("Modo" in c for c in changes)


def test_confirm_dialog_empty_changes():
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.TRADING_SYMBOL = "BTCUSDT"
        mock_settings.TRADING_MODE = "PAPER"
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        mock_settings.ORDER_TYPE = "MARKET"
        mock_settings.LIMIT_PRICE = 0.0
        mock_settings.TRADE_AMOUNT = 10.0
        mock_settings.TRADE_CURRENCY = "USDT"
        mock_settings.STOP_LOSS = 1.01
        mock_settings.STOP_LOSS_TYPE = "PERCENT"
        mock_settings.TIMEFRAME = 1
        mock_settings.TIMEFRAME_UNIT = "MINUTES"

        form = SettingsFormData(
            symbol="BTCUSDT", mode="PAPER", trading_type="SPOT",
            leverage=1, order_type="MARKET", limit_price=0.0,
            amount=10.0, currency="USDT",
            sl=1.01, sl_type="PERCENT", timeframe=1, tf_unit="MINUTES",
        )
        changes = ConfirmDialogHelper.build_changes_summary(form)
        assert len(changes) == 1
        assert "No hay cambios" in changes[0]


def test_mode_section_restore():
    section = TradingModeSection()
    snapshot = {"mode": "LIVE"}
    section.restore(snapshot)
    assert section.get_mode() == "LIVE"


def test_type_section_restore():
    section = TradingTypeSection()
    snapshot = {
        "trading_type": "FUTURES", "leverage": 10,
        "order_type": "LIMIT", "limit_price": 65000.0,
    }
    section.restore(snapshot)
    assert section.get_trading_type() == "FUTURES"
    assert section.get_leverage() == 10
    assert section.get_order_type() == "LIMIT"
    assert section.get_limit_price() == 65000.0


# ---------------------------------------------------------------------------
# Validación de precio límite (LIMIT exige > 0)
# ---------------------------------------------------------------------------
def test_get_limit_price_invalid_text_returns_zero():
    """Texto no numérico no lanza ValueError → 0.0 (inválido, bloquea guardado)."""
    section = TradingTypeSection()
    section._limit_price_field.value = "abc"
    assert section.get_limit_price() == 0.0


def test_get_limit_price_empty_returns_zero():
    section = TradingTypeSection()
    section._limit_price_field.value = ""
    assert section.get_limit_price() == 0.0


def test_get_limit_price_valid_text():
    section = TradingTypeSection()
    section._limit_price_field.value = "65000.5"
    assert section.get_limit_price() == 65000.5


def test_confirm_dialog_shows_limit_price_on_switch():
    """MARKET → LIMIT con precio: el resumen debe mostrar el precio límite
    (bugfix: la condición usa form.order_type, no el valor viejo)."""
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.TRADING_SYMBOL = "BTCUSDT"
        mock_settings.TRADING_MODE = "PAPER"
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        mock_settings.ORDER_TYPE = "MARKET"
        mock_settings.LIMIT_PRICE = 0.0
        mock_settings.TRADE_AMOUNT = 10.0
        mock_settings.TRADE_CURRENCY = "USDT"
        mock_settings.STOP_LOSS = 1.01
        mock_settings.STOP_LOSS_TYPE = "PERCENT"
        mock_settings.TIMEFRAME = 1
        mock_settings.TIMEFRAME_UNIT = "MINUTES"

        form = SettingsFormData(
            symbol="BTCUSDT", mode="PAPER", trading_type="SPOT",
            leverage=1, order_type="LIMIT", limit_price=65000.0,
            amount=10.0, currency="USDT",
            sl=1.01, sl_type="PERCENT", timeframe=1, tf_unit="MINUTES",
        )
        changes = ConfirmDialogHelper.build_changes_summary(form)
        assert any("Precio Límite" in c for c in changes)
        assert any("Orden" in c for c in changes)


# ---------------------------------------------------------------------------
# Hint explicativo del precio límite (Opción A: texto descriptivo visible)
# ---------------------------------------------------------------------------
def test_limit_price_hint_visible_with_limit():
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.ORDER_TYPE = "LIMIT"
        mock_settings.LIMIT_PRICE = 65000.0
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        section = TradingTypeSection()
    assert section._limit_price_field.visible is True
    assert section._limit_price_hint.visible is True


def test_limit_price_hint_hidden_with_market():
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.ORDER_TYPE = "MARKET"
        mock_settings.LIMIT_PRICE = 0.0
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        section = TradingTypeSection()
    assert section._limit_price_field.visible is False
    assert section._limit_price_hint.visible is False


def test_limit_price_hint_toggles_on_order_type_change():
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.ORDER_TYPE = "LIMIT"
        mock_settings.LIMIT_PRICE = 65000.0
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        section = TradingTypeSection()

    event = MagicMock(control=MagicMock(value="MARKET"))
    section._on_order_type_changed(event)
    assert section._limit_price_hint.visible is False

    event = MagicMock(control=MagicMock(value="LIMIT"))
    section._on_order_type_changed(event)
    assert section._limit_price_hint.visible is True


def test_limit_price_hint_follows_restore():
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.ORDER_TYPE = "MARKET"
        mock_settings.LIMIT_PRICE = 0.0
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        section = TradingTypeSection()

    section.restore({
        "trading_type": "SPOT", "leverage": 1,
        "order_type": "LIMIT", "limit_price": 65000.0,
    })
    assert section._limit_price_hint.visible is True

    section.restore({
        "trading_type": "SPOT", "leverage": 1,
        "order_type": "MARKET", "limit_price": 0.0,
    })
    assert section._limit_price_hint.visible is False


# ---------------------------------------------------------------------------
# Error inline de precio límite (debajo del campo, patrón de _amount_error)
# ---------------------------------------------------------------------------
def test_set_limit_price_error_toggles():
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.ORDER_TYPE = "LIMIT"
        mock_settings.LIMIT_PRICE = 65000.0
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        section = TradingTypeSection()

    section.set_limit_price_error("msg error")
    assert section._limit_price_error.visible is True
    assert section._limit_price_error.value == "msg error"

    section.set_limit_price_error(None)
    assert section._limit_price_error.visible is False
    assert section._limit_price_error.value == ""


def test_limit_price_error_positioned_below_field():
    """El error queda inmediatamente después del campo y antes del hint."""
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.ORDER_TYPE = "LIMIT"
        mock_settings.LIMIT_PRICE = 65000.0
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        section = TradingTypeSection()

    controls = section.content.controls
    field_idx = controls.index(section._limit_price_field)
    assert controls[field_idx + 1] is section._limit_price_error
    assert controls[field_idx + 2] is section._limit_price_hint


def test_limit_price_error_hidden_when_switching_to_market():
    """Si el campo se oculta (MARKET), su error inline también."""
    with patch("ui.components.settings_sections.settings") as mock_settings:
        mock_settings.ORDER_TYPE = "LIMIT"
        mock_settings.LIMIT_PRICE = 65000.0
        mock_settings.TRADING_TYPE = "SPOT"
        mock_settings.LEVERAGE = 1
        section = TradingTypeSection()

    section.set_limit_price_error("msg error")
    event = MagicMock(control=MagicMock(value="MARKET"))
    section._on_order_type_changed(event)
    assert section._limit_price_error.visible is False
    assert section._limit_price_error.value == ""


# ---------------------------------------------------------------------------
# Validaciones de datos (monto + stop loss + temporalidad) — Opción B
# ---------------------------------------------------------------------------
def test_validate_amount():
    # Válidos
    assert validate_amount(10.0, "SPOT") is None
    assert validate_amount(50.0, "FUTURES") is None
    assert validate_amount(100.0, "FUTURES") is None
    # Futures con notional < 50 (error Binance -4164)
    err = validate_amount(49.9, "FUTURES")
    assert err is not None and "50" in err
    assert validate_amount(10.0, "FUTURES") is not None
    # Monto inválido (siempre)
    assert validate_amount(0.0, "SPOT") is not None
    assert validate_amount(-5.0, "SPOT") is not None
    assert validate_amount(0.0, "FUTURES") is not None  # > 0 primero


def test_validate_stop_loss():
    assert validate_stop_loss(1.01, "PERCENT") is None
    assert validate_stop_loss(0.5, "USDT") is None
    assert validate_stop_loss(0.0, "PERCENT") is not None
    assert validate_stop_loss(-1.0, "USDT") is not None
    # % con tope 100 (distancia > 100% → precio de SL inválido)
    assert validate_stop_loss(150.0, "PERCENT") is not None
    assert validate_stop_loss(100.0, "PERCENT") is None
    # USDT fijo sin tope superior
    assert validate_stop_loss(500.0, "USDT") is None


def test_validate_timeframe():
    assert validate_timeframe(1) is None
    assert validate_timeframe(5) is None
    assert validate_timeframe(0) is not None
    assert validate_timeframe(-1) is not None


# ---------------------------------------------------------------------------
# Validación de precio límite vs mercado — Opción B
# ---------------------------------------------------------------------------
def test_validate_limit_price_ignored_for_market_order():
    assert validate_limit_price(100.0, 84996.0, "MARKET") is None
    assert validate_limit_price(0.0, 0.0, "MARKET") is None


def test_validate_limit_price_requires_positive():
    err = validate_limit_price(0.0, 84996.0, "LIMIT")
    assert err is not None and "mayor a 0" in err
    assert validate_limit_price(-10.0, 84996.0, "LIMIT") is not None


def test_validate_limit_price_without_reference_skips_proximity():
    # Sin precio de mercado aún: solo aplica la regla > 0
    assert validate_limit_price(100.0, 0.0, "LIMIT") is None
    assert validate_limit_price(100.0, -1.0, "LIMIT") is None


def test_validate_limit_price_within_threshold_ok():
    ref = 84996.0
    ok = ref * 1.04  # 4% por encima: dentro del umbral
    assert validate_limit_price(ok, ref, "LIMIT") is None
    # En los dos sentidos (BUY bajo / SELL alto)
    assert validate_limit_price(ref * 0.97, ref, "LIMIT") is None
    assert validate_limit_price(ref * 1.03, ref, "LIMIT") is None


def test_validate_limit_price_too_far_returns_message():
    ref = 84996.0
    err = validate_limit_price(100.0, ref, "LIMIT")
    assert err is not None
    # Mensaje simple: precio actual + ejemplo de rango válido (ref ±5%)
    assert "Demasiado lejos del precio actual ($84,996.00)" in err
    assert "$80,746.20" in err
    assert "$89,245.80" in err
    assert f"{LIMIT_PRICE_MAX_DEVIATION_PCT:g}%" in err
    # Límite superior también inválido (SELL a 1000 cuando el mercado está en 85k)
    assert validate_limit_price(1000.0, ref, "LIMIT") is not None


def test_validate_limit_price_at_exact_threshold_is_valid():
    ref = 100.0
    inside = ref * (1 + LIMIT_PRICE_MAX_DEVIATION_PCT / 100.0) * 0.999
    assert validate_limit_price(inside, ref, "LIMIT") is None
    outside = ref * (1 + LIMIT_PRICE_MAX_DEVIATION_PCT / 100.0) * 1.001
    assert validate_limit_price(outside, ref, "LIMIT") is not None


def test_get_amount_safe_parse():
    section = OperationParamsSection()
    section._amount_field.value = "abc"
    assert section.get_amount() == 0.0  # sin lanzar ValueError
    section._amount_field.value = ""
    assert section.get_amount() == 0.0  # vacío ya no asume 10.0
    section._amount_field.value = "25.5"
    assert section.get_amount() == 25.5
    section._amount_field.value = "0,5"
    assert section.get_amount() == 0.5


def test_get_sl_safe_parse():
    section = OperationParamsSection()
    section._sl_field.value = "abc"
    assert section.get_sl() == 0.0
    section._sl_field.value = ""
    assert section.get_sl() == 0.0
    section._sl_field.value = "2.5"
    assert section.get_sl() == 2.5
    section._sl_field.value = "0.1"
    assert section.get_sl() == 0.1
    section._sl_field.value = "0,5"
    assert section.get_sl() == 0.5


def test_get_timeframe_safe_parse():
    section = OperationParamsSection()
    section._timeframe_field.value = "abc"
    assert section.get_timeframe() == 0
    section._timeframe_field.value = ""
    assert section.get_timeframe() == 0
    section._timeframe_field.value = "3"
    assert section.get_timeframe() == 3
    section._timeframe_field.value = "2.5"
    assert section.get_timeframe() == 2


def test_set_validation_errors_toggles():
    section = OperationParamsSection()
    section.set_validation_errors("err monto", "err sl", "err tf")
    assert section._amount_error.visible
    assert section._amount_error.value == "err monto"
    assert section._sl_error.visible
    assert section._timeframe_error.visible

    section.set_validation_errors(None, None, None)
    assert not section._amount_error.visible
    assert not section._sl_error.visible
    assert not section._timeframe_error.visible


def test_input_filters_allow_empty_string_for_backspace_deletion():
    """Verifica que los filtros de entrada permitan borrar hasta cadena vacía "" sin bloquearse."""
    import re

    params = OperationParamsSection()
    tt = TradingTypeSection()

    # SL field filter
    sl_filter = params._sl_field.input_filter
    assert sl_filter is not None
    assert re.match(sl_filter.regex_string, "") is not None, "El filtro de SL debe permitir borrar el último dígito (cadena vacía)"
    assert re.match(sl_filter.regex_string, "0.1") is not None
    assert re.match(sl_filter.regex_string, "0,5") is not None
    assert re.match(sl_filter.regex_string, "abc") is None

    # Amount field filter
    amount_filter = params._amount_field.input_filter
    assert amount_filter is not None
    assert re.match(amount_filter.regex_string, "") is not None, "El filtro de Monto debe permitir borrar el último dígito"
    assert re.match(amount_filter.regex_string, "10.5") is not None
    assert re.match(amount_filter.regex_string, "10,5") is not None
    assert re.match(amount_filter.regex_string, "abc") is None

    # Limit price field filter
    lp_filter = tt._limit_price_field.input_filter
    assert lp_filter is not None
    assert re.match(lp_filter.regex_string, "") is not None, "El filtro de Precio Límite debe permitir borrar el último dígito"
    assert re.match(lp_filter.regex_string, "70.5") is not None

    # Timeframe field filter
    tf_filter = params._timeframe_field.input_filter
    assert tf_filter is not None
    assert re.match(tf_filter.regex_string, "") is not None, "El filtro de Temporalidad debe permitir borrar hasta vacío"
    assert re.match(tf_filter.regex_string, "15") is not None


def test_sl_speed_text_empty_or_zero():
    """Verifica que con valor 0 o vacío se muestre un mensaje orientativo y no de scalping."""
    section = OperationParamsSection()
    msg_zero = section._get_sl_speed_text(0.0, "PERCENT")
    assert "mayor a 0" in msg_zero
    assert "MUY RÁPIDO" not in msg_zero

    msg_positive = section._get_sl_speed_text(0.1, "PERCENT")
    assert "MUY RÁPIDO" in msg_positive


def test_sl_field_empty_notify_change():
    """Verifica que vaciar el campo de SL y llamar _notify_change funcione de forma reactiva y segura."""
    changed = False

    def on_change():
        nonlocal changed
        changed = True

    section = OperationParamsSection(on_change=on_change)
    section._sl_field.value = ""
    section._notify_change()

    assert changed
    assert section.get_sl() == 0.0
    assert "mayor a 0" in section._sl_hint_text.value


def test_limit_price_use_market_reference_and_tick_formatting():
    """Usar precio actual redondea al tickSize y nunca usa notación científica."""
    section = TradingTypeSection()
    assert section._use_market_price_btn.disabled is True

    section.set_market_reference(555.119, tick_size=0.01)
    assert section._use_market_price_btn.disabled is False
    section._on_use_market_price(MagicMock())
    assert section._limit_price_field.value == "555.12"
    assert section.get_limit_price() == 555.12

    # Números muy pequeños (PEPE/SHIB) y altos (BTC) sin notación científica
    section.set_limit_price(0.00001234, tick_size=0.00000001)
    assert section._limit_price_field.value == "0.00001234"
    section.set_limit_price(100000.0, tick_size=0.1)
    assert section._limit_price_field.value == "100000"


@pytest.mark.asyncio
async def test_settings_view_autofills_limit_price_on_symbol_switch():
    """Al cambiar de símbolo con LIMIT activo y precio previo obsoleto, auto-rellena el nuevo."""
    from unittest.mock import AsyncMock
    from ui.views.settings_view import SettingsView

    repo = MagicMock()
    repo.get_symbol_price = AsyncMock(return_value=555.11)
    repo.validate_symbol = AsyncMock(return_value=(True, []))
    repo.get_max_leverage = AsyncMock(return_value=75)
    repo.get_symbol_filters = AsyncMock(return_value=None)

    view = SettingsView(symbol_repository=repo)
    view._type_section._order_type_dropdown.value = "LIMIT"
    view._type_section.set_limit_price(113.0, notify=False)  # precio obsoleto (SOLUSDT)
    view._params_section._symbol_picker.set_symbol("BNBUSDT")

    view._pending_limit_autofill = True
    await view._refresh_market_reference()

    assert view._type_section.get_limit_price() == pytest.approx(555.11)
    assert view._pending_limit_autofill is False

