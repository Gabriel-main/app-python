"""
Binance Service — WebSocket y REST async.

Responsabilidades:
- Conectar al stream <symbol>@ticker vía BinanceSocketManager
- Publicar PriceTickEvent al EventBus en cada mensaje recibido
- Publicar ConnectionStatusEvent en cada cambio de estado
- Reconexión automática con backoff exponencial
- Suscribirse a SettingsUpdatedEvent para reconectar con nuevo símbolo/keys
- Soportar Spot, Futures y Cross Margin según TRADING_TYPE
- Consultar y publicar saldos de cuenta (auto-refresh)

En PAPER mode sin API keys: usa un simulador de ticks (MockTickGenerator).
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import time

from core.event_bus import event_bus
from core.events import (
    BalanceSnapshotRequestEvent,
    BalanceUpdateEvent,
    ConnectionStatusEvent,
    ConnectionStatusRequestEvent,
    ConnectionStatusSnapshotEvent,
    OrderExecutedEvent,
    OrderFillEvent,
    PriceTickEvent,
    SettingsUpdatedEvent,
    SymbolsListEvent,
)
from config.settings import settings
from database.db_queue import db_queue
from services.trading_rules import SymbolFilters

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Mock Tick Generator (cuando no hay API keys)
# ---------------------------------------------------------------------------

class MockTickGenerator:
    """Simula un stream de ticks de precio para desarrollo/paper trading."""

    _BASE_PRICES: dict[str, float] = {
        "BTCUSDT": 65_000.0,
        "ETHUSDT": 3_500.0,
        "BNBUSDT": 600.0,
        "SOLUSDT": 89.0,
        "XRPUSDT": 0.60,
        "ADAUSDT": 0.45,
        "DOGEUSDT": 0.12,
    }

    def __init__(self) -> None:
        self._base_price = 65_000.0
        self._tick_count = 0

    def reset_for_symbol(self, symbol: str) -> None:
        """Reset del precio base al cambiar de símbolo."""
        self._base_price = self._BASE_PRICES.get(symbol.upper(), 100.0)
        self._tick_count = 0

    def next_tick(self, symbol: str) -> PriceTickEvent:
        self._tick_count += 1
        pct_noise = random.gauss(0, 0.001)
        pct_wave = math.sin(self._tick_count * 0.1) * 0.002
        self._base_price = max(0.0001, self._base_price * (1 + pct_noise + pct_wave))

        decimals = 4 if self._base_price < 10 else 2
        return PriceTickEvent(
            symbol=symbol,
            price=round(self._base_price, decimals),
            change_pct=round(random.uniform(-3.0, 3.0), 2),
            volume=round(random.uniform(1_000_000, 5_000_000), 2),
            high_24h=round(self._base_price * 1.02, decimals),
            low_24h=round(self._base_price * 0.98, decimals),
            timestamp=time.time(),
        )


# ---------------------------------------------------------------------------
# Binance Service
# ---------------------------------------------------------------------------

class BinanceService:
    """Gestiona la conexión WebSocket a Binance y publica eventos al bus."""

    def __init__(self) -> None:
        self._running: bool = False
        self._stream_task: asyncio.Task | None = None
        self._user_stream_task: asyncio.Task | None = None
        self._client = None
        self._mock = MockTickGenerator()
        self._retry_count: int = 0
        self._connection_status: str = "DISCONNECTED"
        self._restart_lock = asyncio.Lock()

        # Balance auto-refresh
        self._balance_task: asyncio.Task | None = None
        self._balance_refresh_task: asyncio.Task | None = None
        self._balance_interval: float = 30.0  # segundos

        # Cache de símbolos (por mercado + moneda)
        self._symbols_cache: dict[str, list[dict]] = {}
        self._symbols_cache_time: dict[str, float] = {}

        # Cache de filtros de exchange (minQty/stepSize/minNotional)
        self._filters_cache: dict[str, SymbolFilters] = {}
        self._filters_cache_time: dict[str, float] = {}

        # Cache de saldo
        self._balance_cache: BalanceUpdateEvent | None = None
        self._balance_cache_time: float = 0.0

    # ------------------------------------------------------------------
    # Ciclo de vida
    # ------------------------------------------------------------------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._retry_count = 0
        event_bus.subscribe(SettingsUpdatedEvent, self._on_settings_updated)
        event_bus.subscribe(ConnectionStatusRequestEvent, self._on_status_request)
        event_bus.subscribe(BalanceSnapshotRequestEvent, self._on_balance_snapshot_request)
        event_bus.subscribe(OrderExecutedEvent, self._on_order_executed)
        self._stream_task = asyncio.create_task(
            self._run_with_reconnect(self._run_ticker_stream), name="binance_stream"
        )
        self._start_user_stream()
        self._start_balance_loop()
        log.info("BinanceService starting for symbol: %s", settings.TRADING_SYMBOL)

    def _start_user_stream(self) -> None:
        """Arranca el user data stream solo en LIVE con API keys (Q3a)."""
        if not (settings.TRADING_MODE == "LIVE" and settings.has_api_keys()):
            return
        self._user_stream_task = asyncio.create_task(
            self._run_with_reconnect(self._run_user_stream, publish_status=False),
            name="binance_user_stream",
        )
        log.info("User data stream task started (%s)", settings.TRADING_TYPE)

    async def _stop_user_stream(self) -> None:
        if self._user_stream_task:
            self._user_stream_task.cancel()
            try:
                await self._user_stream_task
            except asyncio.CancelledError:
                pass
            self._user_stream_task = None

    async def stop(self) -> None:
        self._running = False
        event_bus.unsubscribe(SettingsUpdatedEvent, self._on_settings_updated)
        event_bus.unsubscribe(ConnectionStatusRequestEvent, self._on_status_request)
        event_bus.unsubscribe(BalanceSnapshotRequestEvent, self._on_balance_snapshot_request)
        event_bus.unsubscribe(OrderExecutedEvent, self._on_order_executed)
        self._stop_balance_loop()
        if self._balance_refresh_task and not self._balance_refresh_task.done():
            self._balance_refresh_task.cancel()
        self._balance_refresh_task = None
        await self._stop_user_stream()
        if self._stream_task:
            self._stream_task.cancel()
            try:
                await self._stream_task
            except asyncio.CancelledError:
                pass
            self._stream_task = None
        await self._close_client()
        log.info("BinanceService stopped")

    # ------------------------------------------------------------------
    # Estado de conexión (para ConnectionIndicator)
    # ------------------------------------------------------------------

    async def _on_status_request(self, event: ConnectionStatusRequestEvent) -> None:
        """Responde con el estado actual de conexión."""
        event_bus.publish(ConnectionStatusSnapshotEvent(
            status=self._connection_status,
            message=self._get_status_message(),
        ))

    async def _on_balance_snapshot_request(self, event: BalanceSnapshotRequestEvent) -> None:
        """Responde inmediatamente al montar la UI con el último saldo o dispara refresh."""
        if self._balance_cache is not None:
            event_bus.publish(self._balance_cache)
        elif self._running:
            self._schedule_balance_refresh()

    def _get_status_message(self) -> str:
        """Genera el mensaje según el estado actual."""
        tt = settings.TRADING_TYPE.capitalize()
        messages = {
            "CONNECTING":   f"Conectando a Binance {tt} ({settings.TRADING_SYMBOL})...",
            "CONNECTED":    f"Binance {tt} API: {settings.TRADING_SYMBOL} (En vivo)",
            "DISCONNECTED": "Desconectado de Binance",
            "RECONNECTING": f"Reconectando a Binance {tt}... (intento {self._retry_count})",
        }
        return messages.get(self._connection_status, self._connection_status)

    async def restart(self) -> None:
        """Reinicia el servicio (usado tras cambio de configuración)."""
        async with self._restart_lock:
            settings.reload_from_env()
            await self.stop()
            self._balance_cache = None
            self._balance_cache_time = 0.0
            self._running = True
            self._retry_count = 0
            event_bus.subscribe(SettingsUpdatedEvent, self._on_settings_updated)
            # Fix: stop() desuscribe ConnectionStatusRequestEvent — re-suscribir
            # aquí, si no, cualquier cambio de settings rompe el snapshot del
            # ConnectionIndicator.
            event_bus.subscribe(ConnectionStatusRequestEvent, self._on_status_request)
            event_bus.subscribe(BalanceSnapshotRequestEvent, self._on_balance_snapshot_request)
            event_bus.subscribe(OrderExecutedEvent, self._on_order_executed)
            self._start_balance_loop()
            self._stream_task = asyncio.create_task(
                self._run_with_reconnect(self._run_ticker_stream), name="binance_stream"
            )
            self._start_user_stream()

    async def _on_order_executed(self, event: OrderExecutedEvent) -> None:
        """En LIVE, una orden invalida la caché y publica saldo fresco."""
        if settings.TRADING_MODE != "LIVE":
            return
        self._balance_cache = None
        self._balance_cache_time = 0.0
        balance = await self.get_balance(asset=settings.TRADE_CURRENCY)
        event_bus.publish(balance)

    # ------------------------------------------------------------------
    # Loop con reconexión automática (backoff exponencial)
    # ------------------------------------------------------------------

    async def _run_ticker_stream(self) -> None:
        """Conecta al WebSocket público de Binance para obtener ticks reales del mercado.

        Binance provee datos públicos de mercado (Spot y Futures) sin requerir API keys.
        Por tanto, tanto en LIVE como en PAPER se conecta al stream real de Binance.
        """
        await self._run_live_stream()

    async def _run_with_reconnect(
        self,
        runner,
        *,
        publish_status: bool = True,
    ) -> None:
        """Loop de reconexión genérico (DRY) para ticker y user stream.

        Cada task mantiene su propio contador de reintentos (los loops no
        interfieren entre sí). `publish_status=False` evita que el user
        stream pise el estado de conexión del ticker en la UI.
        """
        retry = 0
        while self._running:
            try:
                if publish_status:
                    self._connection_status = "CONNECTING"
                    event_bus.publish(ConnectionStatusEvent(
                        status="CONNECTING",
                        message=f"Conectando a {settings.TRADING_SYMBOL}..."
                    ))
                await runner()
                # Si llegamos aquí es porque el stream terminó normalmente
                retry = 0

            except asyncio.CancelledError:
                break
            except Exception as exc:
                retry += 1
                if publish_status:
                    self._retry_count = retry
                delay = min(
                    settings.RECONNECT_BASE_DELAY ** retry,
                    60.0
                )
                log.error(
                    "%s error (retry %d): %s. Waiting %.1fs...",
                    getattr(runner, "__name__", "stream"), retry, exc, delay
                )
                if publish_status:
                    self._connection_status = "RECONNECTING"
                    event_bus.publish(ConnectionStatusEvent(
                        status="RECONNECTING",
                        message=f"Reintentando en {delay:.0f}s... (intento {retry})"
                    ))
                if retry > settings.RECONNECT_MAX_RETRIES:
                    log.critical(
                        "Max retries exceeded for %s. Stopping.",
                        getattr(runner, "__name__", "stream"),
                    )
                    if publish_status:
                        self._connection_status = "DISCONNECTED"
                        event_bus.publish(ConnectionStatusEvent(
                            status="DISCONNECTED",
                            message="Máximo de reintentos alcanzado. Usando simulación...",
                        ))
                    if runner == self._run_ticker_stream:
                        await self._run_mock_stream()
                    break
                await asyncio.sleep(delay)

    # ------------------------------------------------------------------
    # Stream real (Binance WebSocket) — según TRADING_TYPE
    # ------------------------------------------------------------------

    async def _run_live_stream(self) -> None:
        from binance import BinanceSocketManager  # type: ignore
        from binance.exceptions import BinanceAPIException, BinanceRequestException  # type: ignore
        from services.binance_client import create_client

        try:
            self._client = await create_client()

            # Validar símbolo en el mercado seleccionado (SRP: validación separada)
            if not await self._validate_symbol(self._client):
                return

            log.info(
                "Creating %s stream for %s...",
                settings.TRADING_TYPE, settings.TRADING_SYMBOL,
            )

            bm = BinanceSocketManager(self._client)
            symbol_lower = settings.TRADING_SYMBOL.lower()

            # Seleccionar stream según TRADING_TYPE (OCP: un solo punto de ramificación)
            if settings.TRADING_TYPE == "FUTURES":
                stream_context = bm.individual_symbol_ticker_futures_socket(symbol_lower)
            else:  # SPOT / MARGIN
                stream_context = bm.symbol_ticker_socket(symbol_lower)

            async with stream_context as ts:
                self._connection_status = "CONNECTED"
                tt = settings.TRADING_TYPE.capitalize()
                event_bus.publish(ConnectionStatusEvent(
                    status="CONNECTED",
                    message=f"Binance {tt} API: {settings.TRADING_SYMBOL} (En vivo)"
                ))
                log.info("WebSocket connected: %s@ticker (%s)", symbol_lower, settings.TRADING_TYPE)

                while self._running:
                    try:
                        msg = await asyncio.wait_for(ts.recv(), timeout=15.0)
                    except asyncio.TimeoutError:
                        log.warning("No messages in 15s for %s. Stream may be silent.", settings.TRADING_SYMBOL)
                        continue

                    if msg.get("e") == "error":
                        raise Exception(f"WS Error: {msg}")

                    log.debug("Raw WS msg: %s", msg)

                    # Futures messages are wrapped: {"stream": "...", "data": {...}}
                    if "data" in msg:
                        msg = msg["data"]

                    tick = self._parse_binance_ticker(msg)
                    event_bus.publish(tick)
                    db_queue.enqueue(tick)

        except (BinanceAPIException, BinanceRequestException) as exc:
            log.error("Binance API exception (%s): %s", settings.TRADING_TYPE, exc)
            raise
        except Exception as exc:
            log.error("Stream error (%s): %s", settings.TRADING_TYPE, exc)
            raise
        finally:
            await self._close_client()

    # ------------------------------------------------------------------
    # User data stream — fills de órdenes LIMIT en LIVE (Q3a)
    # ------------------------------------------------------------------

    async def _run_user_stream(self) -> None:
        """User data stream (executionReport) → OrderFillEvent.

        Event-driven: la librería gestiona listenKey/keepalive internamente
        (python-binance, sin timers ni polls nuestros — CERO POLLING).
        Cliente propio y local: no comparte self._client con el ticker.
        """
        from binance import BinanceSocketManager  # type: ignore
        from services.binance_client import create_client

        client = await create_client()
        try:
            bm = BinanceSocketManager(client)

            # OCP: un solo punto de ramificación por mercado
            if settings.TRADING_TYPE == "FUTURES":
                stream_context = bm.futures_user_socket()
            elif settings.TRADING_TYPE == "MARGIN":
                stream_context = bm.margin_socket()
            else:  # SPOT
                stream_context = bm.user_socket()

            async with stream_context as ts:
                log.info(
                    "User data stream connected (%s, %s)",
                    settings.TRADING_TYPE, settings.TRADING_SYMBOL,
                )
                while self._running:
                    try:
                        msg = await asyncio.wait_for(ts.recv(), timeout=15.0)
                    except asyncio.TimeoutError:
                        continue  # keepalive interno de la librería

                    if msg.get("e") == "error":
                        raise Exception(f"User WS error: {msg}")

                    if "data" in msg:
                        msg = msg["data"]

                    fill = self._parse_execution_report(msg)
                    if fill is not None:
                        event_bus.publish(fill)
                        log.info(
                            "User stream: %s %s @ %.4f",
                            fill.status, fill.order_id, fill.price,
                        )
                    elif self._is_account_balance_event(msg):
                        self._schedule_balance_refresh()
        finally:
            try:
                await client.close_connection()
            except Exception:
                pass

    @staticmethod
    def _parse_execution_report(msg: dict) -> OrderFillEvent | None:
        """Parsea eventos de orden del user data stream a OrderFillEvent.

        Soporta ambos formatos de Binance:
        - Spot/Margin: `e == "executionReport"` con campos en la raíz.
        - Futures USDⓈ-M: `e == "ORDER_TRADE_UPDATE"` con campos en `msg["o"]`.

        Solo interesan FILLED/CANCELED: NEW/PARTIALLY_FILLED se ignoran
        (un fill parcial no abre posición completa).
        """
        event_type = msg.get("e")
        if event_type == "executionReport":
            payload = msg
        elif event_type == "ORDER_TRADE_UPDATE":
            payload = msg.get("o")
            if not isinstance(payload, dict):
                return None
        else:
            return None

        client_order_id = str(payload.get("c") or "")
        if not client_order_id:
            return None

        status_raw = str(payload.get("X") or "")
        if status_raw == "FILLED":
            status = "FILLED"
        elif status_raw in ("CANCELED", "EXPIRED", "REJECTED"):
            status = "CANCELED"
        else:
            return None  # NEW / PARTIALLY_FILLED

        avg = float(payload.get("ap", 0) or 0)
        if avg <= 0:
            executed = float(payload.get("z", 0) or 0)
            cumulative = float(payload.get("Z", 0) or 0)
            if executed > 0 and cumulative > 0:
                avg = cumulative / executed
        if avg <= 0:
            avg = float(payload.get("L", 0) or 0)

        quantity = float(payload.get("z", 0) or 0) or float(payload.get("q", 0) or 0)

        return OrderFillEvent(
            order_id=client_order_id,
            status=status,
            price=avg,
            quantity=quantity,
            mode="LIVE",
            source="USER_STREAM",
        )

    @staticmethod
    def _is_account_balance_event(msg: dict) -> bool:
        """True si el evento del user stream indica cambio de saldo/margen."""
        return msg.get("e") in ("ACCOUNT_UPDATE", "outboundAccountPosition")

    def _schedule_balance_refresh(self) -> None:
        """Dispara un refresh asíncrono de saldo tras cambio push del WS."""
        if not self._running:
            return
        if self._balance_refresh_task and not self._balance_refresh_task.done():
            return
        self._balance_cache = None
        self._balance_cache_time = 0.0
        self._balance_refresh_task = asyncio.create_task(
            self._refresh_and_publish_balance(),
            name="balance_push_refresh",
        )

    async def _refresh_and_publish_balance(self) -> None:
        """Consulta saldo actualizado y lo publica al EventBus."""
        try:
            balance = await self.get_balance(asset=settings.TRADE_CURRENCY)
            if self._running and (not balance.mode or balance.mode == settings.TRADING_MODE):
                event_bus.publish(balance)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("Push balance refresh error: %s", exc)

    @staticmethod
    def _parse_wallet_balances(wallets: list[dict] | None) -> dict[str, float]:
        """Extrae Earn, Spot, Fondos (Funding) y Futuros desde asset/wallet/balance."""
        mapping = {
            "Earn": "earn",
            "Spot": "spot",
            "Funding": "funding",
            "USDⓈ-M Futures": "futures",
        }
        result = {"earn": 0.0, "spot": 0.0, "funding": 0.0, "futures": 0.0}
        if not isinstance(wallets, list):
            return result
        for entry in wallets:
            key = mapping.get(entry.get("walletName", ""))
            if key:
                result[key] = float(entry.get("balance", 0) or 0)
        return result

    @staticmethod
    def _parse_futures_account(account: dict, asset: str) -> BalanceUpdateEvent:
        """Convierte la respuesta de /fapi/v2/account a BalanceUpdateEvent.

        En Modo Multi-Activos (`multiAssetsMargin=True`), utiliza los totales
        normalizados en USD del nivel superior (`totalWalletBalance`,
        `availableBalance`, `totalCrossUnPnl`) y extrae el desglose de
        colaterales con `walletBalance > 0`.
        """
        multi_assets = bool(account.get("multiAssetsMargin", False))
        assets_list = account.get("assets") or []
        collateral: dict[str, float] = {}
        for item in assets_list:
            name = item.get("asset")
            wb = float(item.get("walletBalance", 0) or 0)
            if name and wb > 0:
                collateral[str(name)] = wb

        if multi_assets:
            free = float(account.get("totalWalletBalance", 0) or 0)
            available = float(account.get("availableBalance", 0) or 0)
            raw_pnl = account.get("totalCrossUnPnl", account.get("totalUnrealizedProfit", 0))
            unrealized_pnl = float(raw_pnl or 0)
            return BalanceUpdateEvent(
                asset=asset,
                trading_type="FUTURES",
                free=free,
                available=available,
                unrealized_pnl=unrealized_pnl,
                multi_assets_mode=True,
                collateral_assets=collateral,
            )

        entry = next((a for a in assets_list if a.get("asset") == asset), None)
        free = float(entry.get("walletBalance", 0) or 0) if entry else 0.0
        available = float(entry.get("availableBalance", 0) or 0) if entry else 0.0
        raw_pnl = (
            entry.get("crossUnPnl", entry.get("unrealizedProfit", 0))
            if entry else 0
        )
        unrealized_pnl = float(raw_pnl or 0)
        single_collateral = {asset: free} if free > 0 else {}
        return BalanceUpdateEvent(
            asset=asset,
            trading_type="FUTURES",
            free=free,
            available=available,
            unrealized_pnl=unrealized_pnl,
            multi_assets_mode=False,
            collateral_assets=single_collateral,
        )

    @staticmethod
    def _normalize_price(ticker: dict, trading_type: str) -> str:
        """Extrae el precio de un ticker según el mercado (DRY)."""
        if trading_type == "FUTURES":
            return ticker.get("lastPrice", "0.00000000")
        return ticker.get("price", "0.00000000")

    @staticmethod
    async def validate_symbol_for_market(
        client, symbol: str, trading_type: str,
    ) -> tuple[bool, list[str]]:
        """Valida si un símbolo existe en un mercado. Retorna (existe, disponibles)."""
        symbol_upper = symbol.upper()
        try:
            if trading_type == "FUTURES":
                info = await client.futures_exchange_info()
            else:
                info = await client.get_exchange_info()
            symbols = [s["symbol"] for s in info.get("symbols", [])]
            return symbol_upper in symbols, symbols
        except Exception as exc:
            log.error("Failed to validate symbol: %s", exc)
            return False, []

    @staticmethod
    async def get_max_leverage(client, symbol: str, trading_type: str) -> int:
        """Obtiene el leverage máximo permitido por Binance para un símbolo.

        FUTURES: consulta GET /fapi/v1/leverageBracket → initialLeverage
                 del bracket con mayor tier (ej: BTCUSDT=125, SOLUSDT=100).
        MARGIN:  Binance Cross Margin solo permite 3x o 5x.
        SPOT:    leverage no aplica → 1.

        Fallback en excepción: 20 (conservador).
        """
        if trading_type == "SPOT":
            return 1
        if trading_type == "MARGIN":
            return 5
        try:
            brackets = await client.futures_leverage_bracket(symbol=symbol.upper())
            if brackets and isinstance(brackets, list):
                # Respuesta: [{symbol: ..., brackets: [{bracket:1, initialLeverage:150, ...}, ...]}]
                # El primer bracket tiene el leverage máximo.
                inner = brackets[0].get("brackets", [])
                if inner:
                    return int(inner[0].get("initialLeverage", 20))
        except Exception as exc:
            log.error("Failed to get max leverage for %s: %s", symbol, exc)
        return 20

    async def _validate_symbol(self, client) -> bool:
        """Valida que el símbolo exista en el mercado seleccionado."""
        exists, _ = await self.validate_symbol_for_market(
            client, settings.TRADING_SYMBOL, settings.TRADING_TYPE,
        )
        if not exists:
            log.warning(
                "Symbol %s not found in %s",
                settings.TRADING_SYMBOL, settings.TRADING_TYPE,
            )
            self._connection_status = "DISCONNECTED"
            event_bus.publish(ConnectionStatusEvent(
                status="DISCONNECTED",
                message=f"{settings.TRADING_SYMBOL} no existe en {settings.TRADING_TYPE}.",
            ))
        return exists

    # ------------------------------------------------------------------
    # Stream simulado (Paper mode sin keys)
    # ------------------------------------------------------------------

    async def _run_mock_stream(self) -> None:
        log.warning("No API keys found. Running MOCK tick generator.")
        self._connection_status = "CONNECTED"
        event_bus.publish(ConnectionStatusEvent(
            status="CONNECTED",
            message=f"Simulador Local: {settings.TRADING_SYMBOL} (Sin conexión a Binance)"
        ))
        self._mock.reset_for_symbol(settings.TRADING_SYMBOL)
        interval = 1.5
        while self._running:
            tick = self._mock.next_tick(settings.TRADING_SYMBOL)
            event_bus.publish(tick)
            db_queue.enqueue(tick)
            await asyncio.sleep(interval)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _parse_binance_ticker(self, msg: dict) -> PriceTickEvent:
        return PriceTickEvent(
            symbol=msg.get("s", settings.TRADING_SYMBOL),
            price=float(msg.get("c", 0)),       # close price (current)
            change_pct=float(msg.get("P", 0)),  # price change %
            volume=float(msg.get("q", 0)),       # quote asset volume
            high_24h=float(msg.get("h", 0)),
            low_24h=float(msg.get("l", 0)),
            timestamp=time.time(),
        )

    async def _close_client(self) -> None:
        if self._client:
            try:
                await self._client.close_connection()
            except Exception:
                pass
            self._client = None

    async def _on_settings_updated(self, event: SettingsUpdatedEvent) -> None:
        """Reacciona a cambios de configuración desde la UI."""
        log.info("Settings updated. Restarting BinanceService...")
        await self.restart()

    # ------------------------------------------------------------------
    # Consulta de símbolos (USDT/USDC) con precios
    # ------------------------------------------------------------------

    def clear_symbols_cache(self) -> None:
        """Limpia el caché de símbolos (y filtros) para forzar recarga."""
        self._symbols_cache = {}
        self._symbols_cache_time = {}
        self._filters_cache = {}
        self._filters_cache_time = {}

    async def get_trading_symbols(self, trading_type: str = "SPOT", currency: str | None = None) -> list[dict]:
        """Obtiene símbolos disponibles (USDT/USDC) con precios actuales.
        Cache de 60 segundos por mercado para evitar rate limits."""
        currency = currency or settings.TRADE_CURRENCY
        cache_key = f"{trading_type}_{currency}"
        now = time.time()
        if cache_key in self._symbols_cache and (now - self._symbols_cache_time.get(cache_key, 0)) < 60.0:
            cached = self._symbols_cache[cache_key]
            event_bus.publish(SymbolsListEvent(symbols=cached, trading_type=trading_type))
            return cached

        from services.binance_client import create_client

        client = None
        try:
            client = await create_client()

            if trading_type == "FUTURES":
                exchange_info = await client.futures_exchange_info()
                all_prices = await client.futures_ticker()
            else:  # SPOT / MARGIN
                exchange_info = await client.get_exchange_info()
                all_prices = await client.get_all_tickers()

            price_map = {
                t["symbol"]: self._normalize_price(t, trading_type)
                for t in all_prices
            }

            deduped: dict[str, dict] = {}
            for s in exchange_info["symbols"]:
                if s["quoteAsset"] == currency and s["status"] == "TRADING":
                    if trading_type == "FUTURES" and s.get("contractType") != "PERPETUAL":
                        continue
                    symbol = s["symbol"]
                    deduped[symbol] = {
                        "symbol": symbol,
                        "base_asset": s["baseAsset"],
                        "quote_asset": s["quoteAsset"],
                        "price": price_map.get(symbol, "0.00000000"),
                    }
            results = list(deduped.values())

            # Ordenar por precio descendente (BTC primero)
            results.sort(key=lambda x: float(x["price"]), reverse=True)

            self._symbols_cache[cache_key] = results
            self._symbols_cache_time[cache_key] = now

            event_bus.publish(SymbolsListEvent(symbols=results, trading_type=trading_type))
            log.info("Loaded %d %s %s symbols from Binance", len(results), currency, trading_type)
            return results

        except Exception as exc:
            log.error("Error fetching %s symbols: %s", trading_type, exc)
            return self._symbols_cache.get(cache_key, [])
        finally:
            if client:
                try:
                    await client.close_connection()
                except Exception:
                    pass

    async def get_symbol_price(self, symbol: str) -> float:
        """Obtiene el precio actual de un símbolo específico."""
        from services.binance_client import create_client

        client = None
        try:
            client = await create_client()
            ticker = await client.get_symbol_ticker(symbol=symbol)
            return float(ticker.get("price", 0))
        except Exception as exc:
            log.error("Error fetching price for %s: %s", symbol, exc)
            return 0.0
        finally:
            if client:
                try:
                    await client.close_connection()
                except Exception:
                    pass

    async def get_symbol_filters(
        self, symbol: str, trading_type: str = "SPOT",
    ) -> SymbolFilters:
        """Filtros LOT_SIZE/NOTIONAL del símbolo (cache 60s, fail-open).

        SRP: único punto que lee exchangeInfo para sizing. Si falla devuelve
        `SymbolFilters.unknown()` — el caller decide (fail-open, no bloquea).
        """
        from services.binance_client import create_client

        key = f"{trading_type}:{symbol.upper()}"
        now = time.time()
        cached = self._filters_cache.get(key)
        if cached is not None and (now - self._filters_cache_time.get(key, 0.0)) < 60.0:
            return cached

        client = None
        try:
            client = await create_client()
            if trading_type == "FUTURES":
                info = await client.futures_exchange_info()
            else:
                info = await client.get_exchange_info()
            filters = SymbolFilters.from_exchange_info(info, symbol)
        except Exception as exc:
            log.warning("Failed to fetch symbol filters for %s: %s", key, exc)
            return SymbolFilters.unknown(symbol.upper())
        finally:
            if client:
                try:
                    await client.close_connection()
                except Exception:
                    pass

        if filters is None:
            log.warning("No filters found for %s in %s", symbol, trading_type)
            return SymbolFilters.unknown(symbol.upper())

        self._filters_cache[key] = filters
        self._filters_cache_time[key] = now
        return filters

    # ------------------------------------------------------------------
    # Consulta de saldo (Account Balance)
    # ------------------------------------------------------------------

    async def get_balance(self, asset: str = "USDT") -> BalanceUpdateEvent:
        """Consulta el saldo según TRADING_TYPE actual. Cache de 5 segundos."""
        now = time.time()
        if (
            self._balance_cache
            and (now - self._balance_cache_time) < 5.0
            and self._balance_cache.asset == asset
            and self._balance_cache.trading_type == settings.TRADING_TYPE
            and (not self._balance_cache.mode or self._balance_cache.mode == settings.TRADING_MODE)
        ):
            return self._balance_cache

        # En PAPER mode o sin API keys, retornar saldo mock
        if settings.TRADING_MODE == "PAPER" or not settings.has_api_keys():
            from services.paper_balance import paper_balance
            balance = paper_balance.get_balance()
            event = BalanceUpdateEvent(
                asset=asset,
                trading_type=settings.TRADING_TYPE,
                free=balance,
                available=balance,
                wallet_spot=balance if settings.TRADING_TYPE != "FUTURES" else 0.0,
                wallet_futures=balance if settings.TRADING_TYPE == "FUTURES" else 0.0,
                mode=settings.TRADING_MODE,
            )
            self._balance_cache = event
            self._balance_cache_time = now
            return event

        from services.binance_client import create_client

        client = None
        try:
            client = await create_client()

            event = BalanceUpdateEvent(
                asset=asset,
                trading_type=settings.TRADING_TYPE,
                free=0.0,
                mode="LIVE",
            )

            if settings.TRADING_TYPE == "FUTURES":
                account = await client.futures_account()
                event = self._parse_futures_account(account, asset)
                event.mode = "LIVE"
                log.debug(
                    "Futures balance [%s] multi=%s free=%.4f avail=%.4f collateral=%s",
                    asset,
                    event.multi_assets_mode,
                    event.free,
                    event.available,
                    event.collateral_assets,
                )

            elif settings.TRADING_TYPE == "MARGIN":
                account = await client.get_margin_account()
                entry = next(
                    (a for a in account.get("userAssets", []) if a["asset"] == asset),
                    None,
                )
                if entry:
                    event.free = float(entry.get("free", 0))
                    event.locked = float(entry.get("locked", 0))
                    event.borrowed = float(entry.get("borrowed", 0))
                    event.interest = float(entry.get("interest", 0))
                event.margin_level = float(account.get("marginLevel", 0))

            else:  # SPOT
                balance = await client.get_asset_balance(asset=asset)
                if balance:
                    event.free = float(balance.get("free", 0))
                    event.locked = float(balance.get("locked", 0))

            # Desglose de las 4 billeteras (Earn, Spot, Fondos, Futuros)
            if not settings.BINANCE_TESTNET:
                try:
                    raw_wallets = await client._request_margin_api(
                        "get", "asset/wallet/balance", True, data={"quoteAsset": asset}
                    )
                    breakdown = self._parse_wallet_balances(raw_wallets)
                    event.wallet_earn = breakdown["earn"]
                    event.wallet_spot = breakdown["spot"]
                    event.wallet_funding = breakdown["funding"]
                    event.wallet_futures = breakdown["futures"]
                except Exception as exc:
                    log.debug("Wallet breakdown unavailable: %s", exc)

                # Fallbacks directos si wallet/balance no reportó Earn o Funding
                if event.wallet_earn == 0.0 and asset == "USDT":
                    try:
                        se = await client._request_margin_api(
                            "get", "simple-earn/account", True, data={}
                        )
                        event.wallet_earn = float(se.get("totalAmountInUSDT", 0) or 0)
                    except Exception as exc:
                        log.debug("Simple Earn fallback unavailable: %s", exc)

                if event.wallet_funding == 0.0:
                    try:
                        fw = await client.funding_wallet(asset=asset)
                        event.wallet_funding = sum(
                            float(x.get("free", 0) or 0)
                            + float(x.get("locked", 0) or 0)
                            + float(x.get("freeze", 0) or 0)
                            for x in (fw or [])
                        )
                    except Exception as exc:
                        log.debug("Funding fallback unavailable: %s", exc)

            if settings.TRADING_TYPE == "FUTURES" and event.wallet_futures == 0.0 and event.free > 0.0:
                event.wallet_futures = event.free
            elif settings.TRADING_TYPE == "SPOT" and event.wallet_spot == 0.0 and (event.free + event.locked) > 0.0:
                event.wallet_spot = event.free + event.locked

            log.info(
                "LIVE balance [%s %s]: free=%.4f avail=%.4f | earn=%.4f spot=%.4f funding=%.4f futures=%.4f",
                settings.TRADING_TYPE,
                asset,
                event.free,
                event.available,
                event.wallet_earn,
                event.wallet_spot,
                event.wallet_funding,
                event.wallet_futures,
            )

            self._balance_cache = event
            self._balance_cache_time = now
            return event

        except Exception as exc:
            log.error("Error fetching balance: %s", exc)
            return BalanceUpdateEvent(
                asset=asset,
                trading_type=settings.TRADING_TYPE,
                free=0.0,
                available=0.0,
                mode="LIVE",
                error=str(exc),
            )
        finally:
            if client:
                try:
                    await client.close_connection()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Balance auto-refresh loop
    # ------------------------------------------------------------------

    def _start_balance_loop(self) -> None:
        """Inicia el loop de auto-refresh de saldo."""
        self._stop_balance_loop()
        # 30s en LIVE, 60s en PAPER
        self._balance_interval = 30.0 if settings.TRADING_MODE == "LIVE" else 60.0
        self._balance_task = asyncio.create_task(
            self._balance_loop(), name="balance_loop"
        )
        log.info("Balance loop started (interval: %.0fs)", self._balance_interval)

    def _stop_balance_loop(self) -> None:
        """Detiene el loop de auto-refresh de saldo."""
        if self._balance_task:
            self._balance_task.cancel()
            self._balance_task = None

    async def _balance_loop(self) -> None:
        """Loop que consulta y publica saldo periódicamente."""
        try:
            # Primera consulta inmediata
            balance = await self.get_balance(asset=settings.TRADE_CURRENCY)
            event_bus.publish(balance)

            while self._running:
                await asyncio.sleep(self._balance_interval)
                if not self._running:
                    break
                balance = await self.get_balance(asset=settings.TRADE_CURRENCY)
                event_bus.publish(balance)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.error("Balance loop error: %s", exc)


# Instancia global singleton
binance_service = BinanceService()
