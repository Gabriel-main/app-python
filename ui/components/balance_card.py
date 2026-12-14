"""
BalanceCard — Card "Mi dinero" con desglose de billeteras en Binance.

Muestra por separado los saldos de:
- Earn (Simple Earn Flexible/Locked)
- Spot
- Fondos (Funding)
- Futuros (USDⓈ-M Futures, incluyendo soporte Multi-Activos)

Cumple:
- SRP: Solo presenta saldos recibidos por EventBus
- DRY: Reutiliza StatCard._STYLE, Badge y factory de celdas de billetera
- PERFORMANCE: Un solo render por evento mediante update_batcher
"""
from __future__ import annotations

import time
from typing import Any

import flet as ft

from config.settings import settings
from core.event_bus import event_bus
from core.events import (
    BalanceSnapshotRequestEvent,
    BalanceUpdateEvent,
    SettingsUpdatedEvent,
)
from core.update_batcher import update_batcher
from ui.components.badges import Badge
from ui.components.balance_display import format_amount, format_collateral_summary
from ui.components.base import EventBusSubscriber
from ui.components.colors import TRADING_TYPE_COLORS
from ui.components.stat_card import StatCard

_WALLET_SPECS: tuple[tuple[str, str, ft.Color], ...] = (
    ("earn", "Earn", ft.Colors.AMBER_400),
    ("spot", "Spot", ft.Colors.BLUE_400),
    ("funding", "Fondos", ft.Colors.TEAL_400),
    ("futures", "Futuros", ft.Colors.PURPLE_400),
)

_ACTIVE_WALLET_BY_TYPE: dict[str, str] = {
    "SPOT": "spot",
    "FUTURES": "futures",
}


class BalanceCard(ft.Container, EventBusSubscriber):
    """Card que muestra los fondos separados en Earn, Spot, Fondos y Futuros."""

    def __init__(self) -> None:
        super().__init__()
        self.expand = True
        for key, value in StatCard._STYLE.items():
            setattr(self, key, value)

        self._last_update: float = 0.0

        type_info = TRADING_TYPE_COLORS.get(settings.TRADING_TYPE, TRADING_TYPE_COLORS["SPOT"])
        self._type_badge = Badge(
            label=type_info[2], fg_color=type_info[0], bg_color=type_info[1]
        )
        self._multi_badge = Badge(
            label="MULTI",
            fg_color=ft.Colors.CYAN_300,
            bg_color=ft.Colors.CYAN_900,
            size=9,
        )
        self._multi_badge.visible = False
        self._multi_spacer = ft.Container(width=4, visible=False)

        self._loading = ft.ProgressRing(
            width=14, height=14, stroke_width=2,
            color=ft.Colors.CYAN_400, visible=False,
        )

        self._wallet_tiles: dict[str, dict[str, Any]] = {
            key: self._build_wallet_tile(label, accent)
            for key, label, accent in _WALLET_SPECS
        }

        self._collateral_text = ft.Text(
            "",
            size=10,
            color=ft.Colors.CYAN_200,
            visible=False,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._time_text = ft.Text("Sin datos", size=9, color=ft.Colors.BLUE_GREY_500)
        self._total_text = ft.Text(
            "Total: ---",
            size=10,
            weight=ft.FontWeight.W_600,
            color=ft.Colors.BLUE_GREY_300,
        )

        self.content = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Text(
                            "💰 Mi dinero",
                            size=14,
                            weight=ft.FontWeight.W_600,
                            color=ft.Colors.WHITE,
                            expand=True,
                            no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        self._type_badge,
                        self._multi_spacer,
                        self._multi_badge,
                        ft.Container(width=4),
                        self._loading,
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Container(height=10),
                ft.Column(
                    controls=[
                        ft.Row(
                            controls=[
                                self._wallet_tiles["earn"]["container"],
                                self._wallet_tiles["spot"]["container"],
                            ],
                            spacing=8,
                        ),
                        ft.Row(
                            controls=[
                                self._wallet_tiles["funding"]["container"],
                                self._wallet_tiles["futures"]["container"],
                            ],
                            spacing=8,
                        ),
                    ],
                    spacing=8,
                ),
                ft.Container(height=8),
                self._collateral_text,
                ft.Row(
                    controls=[self._time_text, self._total_text],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=0,
        )

        self._event_subscriptions = [
            (BalanceUpdateEvent, self._on_balance_update),
            (SettingsUpdatedEvent, self._on_settings_updated),
        ]

    @staticmethod
    def _build_wallet_tile(label: str, accent: ft.Color) -> dict[str, Any]:
        """Construye una celda compacta para una billetera individual (DRY)."""
        dot = ft.Container(width=6, height=6, border_radius=3, bgcolor=accent)
        title_text = ft.Text(label, size=11, color=ft.Colors.BLUE_GREY_300)
        value_text = ft.Text(
            "---",
            size=14,
            weight=ft.FontWeight.BOLD,
            color=ft.Colors.WHITE,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        detail_text = ft.Text(
            "",
            size=9,
            color=ft.Colors.BLUE_GREY_400,
            visible=False,
            no_wrap=True,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        container = ft.Container(
            expand=True,
            bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.WHITE),
            border_radius=10,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.06, ft.Colors.WHITE)),
            padding=ft.Padding(left=10, right=10, top=8, bottom=8),
            content=ft.Column(
                controls=[
                    ft.Row(
                        controls=[dot, title_text],
                        spacing=5,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    value_text,
                    detail_text,
                ],
                spacing=2,
            ),
        )
        return {
            "container": container,
            "accent": accent,
            "value": value_text,
            "detail": detail_text,
        }

    def did_mount(self) -> None:
        self._setup_subscriptions()
        self._sync_from_settings()
        event_bus.publish(BalanceSnapshotRequestEvent())

    def will_unmount(self) -> None:
        self._teardown_subscriptions()

    def _sync_from_settings(self) -> None:
        """Sincroniza badge de mercado y resalte de billetera activa. Sin update()."""
        type_info = TRADING_TYPE_COLORS.get(settings.TRADING_TYPE, TRADING_TYPE_COLORS["SPOT"])
        self._type_badge.update_label(type_info[2], fg_color=type_info[0], bg_color=type_info[1])
        if settings.TRADING_TYPE != "FUTURES":
            self._multi_badge.visible = False
            self._multi_spacer.visible = False
            self._collateral_text.visible = False

        active_key = _ACTIVE_WALLET_BY_TYPE.get(settings.TRADING_TYPE)
        for key, tile in self._wallet_tiles.items():
            is_active = key == active_key
            border_color = (
                ft.Colors.with_opacity(0.45, tile["accent"])
                if is_active
                else ft.Colors.with_opacity(0.06, ft.Colors.WHITE)
            )
            tile["container"].border = ft.Border.all(1, border_color)

    async def _on_balance_update(self, event: BalanceUpdateEvent) -> None:
        """Actualiza Earn, Spot, Fondos y Futuros por separado en un solo render."""
        event_mode = getattr(event, "mode", "")
        if event_mode and event_mode != settings.TRADING_MODE:
            return
        self._sync_from_settings()
        self._last_update = event.timestamp
        self._loading.visible = False

        if getattr(event, "error", None):
            self._multi_badge.visible = False
            self._multi_spacer.visible = False
            self._collateral_text.visible = False
            for tile in self._wallet_tiles.values():
                tile["value"].value = "---"
                tile["detail"].visible = False
            self._total_text.value = "Total: ---"
            self._time_text.value = "Error al consultar saldo"
            self._time_text.color = ft.Colors.AMBER_400
            update_batcher.mark_dirty(self)
            return

        is_multi = (
            event.trading_type == "FUTURES"
            and getattr(event, "multi_assets_mode", False) is True
        )
        self._multi_badge.visible = is_multi
        self._multi_spacer.visible = is_multi

        summary = format_collateral_summary(event)
        if summary:
            self._collateral_text.value = summary
            self._collateral_text.visible = True
        else:
            self._collateral_text.visible = False

        wallets = {
            "earn": float(getattr(event, "wallet_earn", 0.0) or 0.0),
            "spot": float(getattr(event, "wallet_spot", 0.0) or 0.0),
            "funding": float(getattr(event, "wallet_funding", 0.0) or 0.0),
            "futures": float(getattr(event, "wallet_futures", 0.0) or 0.0),
        }
        for key, amount in wallets.items():
            self._wallet_tiles[key]["value"].value = format_amount(amount)
            self._wallet_tiles[key]["detail"].visible = False

        if event.trading_type == "SPOT" and event.locked > 0:
            spot_detail = self._wallet_tiles["spot"]["detail"]
            spot_detail.value = f"Bloq: {format_amount(event.locked)}"
            spot_detail.visible = True

        if event.trading_type == "FUTURES":
            fut_parts: list[str] = []
            if event.available > 0 or event.unrealized_pnl != 0:
                fut_parts.append(f"Disp: {format_amount(event.available)}")
            if event.unrealized_pnl != 0:
                sign = "+" if event.unrealized_pnl > 0 else ""
                fut_parts.append(f"PnL: {sign}{format_amount(event.unrealized_pnl)}")
            if fut_parts:
                fut_detail = self._wallet_tiles["futures"]["detail"]
                fut_detail.value = " · ".join(fut_parts)
                fut_detail.visible = True

        total = sum(wallets.values())
        self._total_text.value = f"Total: {format_amount(total)}"
        self._time_text.color = ft.Colors.BLUE_GREY_500
        self._update_timestamp()
        update_batcher.mark_dirty(self)

    async def _on_settings_updated(self, event: SettingsUpdatedEvent) -> None:
        """Actualiza badge, resalte activo e indicador de carga."""
        self._sync_from_settings()
        self._loading.visible = True
        self._time_text.color = ft.Colors.BLUE_GREY_500
        self._time_text.value = f"Cargando saldo de {event.trading_type}..."
        update_batcher.mark_dirty(self)

    def _update_timestamp(self) -> None:
        elapsed = time.time() - self._last_update
        if elapsed < 5:
            self._time_text.value = "Actualizado ahora"
        elif elapsed < 60:
            self._time_text.value = f"hace {int(elapsed)}s"
        else:
            self._time_text.value = f"hace {int(elapsed / 60)}m"
