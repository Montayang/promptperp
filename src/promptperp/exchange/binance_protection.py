from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

from promptperp.config import RuntimeConfig
from promptperp.domain import (
    OrderSide,
    PositionSide,
    ProtectionClose,
    RequestRejected,
    RequestUnknown,
    ResponseShapeError,
)
from promptperp.exchange.binance_futures import BinanceFuturesAdapter

if TYPE_CHECKING:
    from promptperp.execution.models import ExecutionSnapshot


class BinanceProtectionAdapter:
    """USD-M conditional stop/take-profit adapter with strict confirmation."""

    _INACTIVE = frozenset({"CANCELED", "CANCELLED", "EXPIRED"})
    _TRIGGERED = frozenset({"TRIGGERED", "FINISHED"})

    def __init__(
        self,
        *,
        rest_api: Any,
        runtime_config: RuntimeConfig,
        futures: BinanceFuturesAdapter,
        stop_loss_ratio: Decimal,
        take_profit_ratio: Decimal,
    ) -> None:
        if not Decimal("0") < stop_loss_ratio < Decimal("1"):
            raise ValueError("stop-loss ratio must be between zero and one")
        if take_profit_ratio <= 0 or not take_profit_ratio.is_finite():
            raise ValueError("take-profit ratio must be finite and positive")
        self._rest_api = rest_api
        self._runtime_config = runtime_config
        self._futures = futures
        self._stop_loss_ratio = stop_loss_ratio
        self._take_profit_ratio = take_profit_ratio

    def update_runtime_config(self, runtime_config: RuntimeConfig) -> None:
        """Replace the immutable approval after a supervised universe refresh."""

        self._runtime_config = runtime_config

    def place_protection(
        self,
        *,
        snapshot: ExecutionSnapshot,
        stop_client_order_id: str,
        take_profit_client_order_id: str,
    ) -> None:
        if (
            not stop_client_order_id
            or not take_profit_client_order_id
            or stop_client_order_id == take_profit_client_order_id
        ):
            raise RequestRejected(
                "two distinct protection client identities are required"
            )
        stop_price = self._expected_trigger(snapshot, "STOP")
        take_price = self._expected_trigger(snapshot, "TAKE_PROFIT")
        self._place_one(
            snapshot=snapshot,
            role="STOP",
            order_type="STOP_MARKET",
            trigger_price=stop_price,
            client_order_id=stop_client_order_id,
        )
        self._place_one(
            snapshot=snapshot,
            role="TAKE_PROFIT",
            order_type="TAKE_PROFIT_MARKET",
            trigger_price=take_price,
            client_order_id=take_profit_client_order_id,
        )

    def get_protection_order_id(
        self,
        *,
        snapshot: ExecutionSnapshot,
        client_order_id: str,
        role: str,
    ) -> str | None:
        row = self._match(self._history(snapshot.intent.symbol), client_order_id)
        if row is None:
            return None
        identity, status, actual = self._validate_algo(
            row, snapshot=snapshot, role=role
        )
        if status != "NEW" or actual is not None:
            raise ResponseShapeError("protection is not confirmed active")
        return identity

    def _owned_pair(
        self, snapshot: ExecutionSnapshot
    ) -> dict[str, tuple[str, str | None]]:
        """Validate both roles from one observation before any cleanup write."""
        rows = self._history(snapshot.intent.symbol)
        pair = {}
        for role, client, expected in (
            ("STOP", snapshot.stop_client_order_id, snapshot.stop_exchange_order_id),
            (
                "TAKE_PROFIT",
                snapshot.take_profit_client_order_id,
                snapshot.take_profit_exchange_order_id,
            ),
        ):
            if not client or client in pair or not expected:
                raise ResponseShapeError("missing or ambiguous protection identity")
            row = self._match(rows, client)
            if row is None:
                raise ResponseShapeError("owned protection order is missing")
            identity, status, actual = self._validate_algo(
                row, snapshot=snapshot, role=role
            )
            if identity != expected:
                raise ResponseShapeError("owned protection identity changed")
            pair[client] = (status, actual)
        if snapshot.stop_exchange_order_id == snapshot.take_profit_exchange_order_id:
            raise ResponseShapeError("duplicate exchange protection identity")
        if sum(actual is not None for _, actual in pair.values()) > 1:
            raise ResponseShapeError(
                "multiple protection orders claim to have triggered"
            )
        return pair

    def get_triggered_close(
        self,
        *,
        snapshot: ExecutionSnapshot,
    ) -> ProtectionClose | None:
        pair = self._owned_pair(snapshot)
        for status, actual in pair.values():
            if (actual is None and status != "NEW") or (
                actual is not None and status not in self._TRIGGERED
            ):
                raise ResponseShapeError("inconsistent protection status or trigger")
        for client, (_, actual) in pair.items():
            if actual is not None:
                order = self._futures.get_order(
                    symbol=snapshot.intent.symbol, order_id=actual
                )
                return ProtectionClose(protection_client_order_id=client, order=order)
        return None

    def _pending_cleanup(self, snapshot: ExecutionSnapshot) -> list[str]:
        pending = []
        for client, (status, actual) in self._owned_pair(snapshot).items():
            if client == snapshot.close_client_order_id:
                if (
                    status not in self._TRIGGERED
                    or actual != snapshot.close_exchange_order_id
                ):
                    raise ResponseShapeError(
                        "trigger does not match the confirmed close"
                    )
            elif actual is not None:
                raise ResponseShapeError(
                    "unexpected second exit during protection cleanup"
                )
            elif status == "NEW":
                pending.append(client)
            elif status not in self._INACTIVE:
                raise ResponseShapeError("protection cleanup outcome is unknown")
        return pending

    def cancel_open_protection(self, *, snapshot: ExecutionSnapshot) -> None:
        """Cancel only a confirmed close's remaining live protection."""
        from promptperp.execution.models import ExecutionState

        if snapshot.state is not ExecutionState.CLOSED:
            raise RequestUnknown("protection cleanup requires a confirmed full close")
        trade_api = getattr(self._rest_api, "_tradeApi", None)
        if trade_api is None or not hasattr(trade_api, "cancel_algo_order"):
            raise RequestUnknown("conditional-order cancellation is unavailable")
        pending = self._pending_cleanup(snapshot)
        while pending:
            client = pending[0]
            self._runtime_config.require_account_mutation(
                "cancel futures protection",
                symbol=snapshot.intent.symbol,
                side=self._opposite_side(snapshot.intent.side).value,
            )
            try:
                trade_api.cancel_algo_order(client_algo_id=client)
            except Exception as exc:
                raise RequestUnknown(
                    "conditional-order cancellation outcome is unknown"
                ) from exc
            remaining = self._pending_cleanup(snapshot)
            if not set(remaining).issubset(pending[1:]):
                raise RequestUnknown("conditional-order cancellation is not confirmed")
            pending = remaining

    def _place_one(
        self,
        *,
        snapshot: ExecutionSnapshot,
        role: str,
        order_type: str,
        trigger_price: Decimal,
        client_order_id: str,
    ) -> None:
        side = self._opposite_side(snapshot.intent.side)
        self._runtime_config.require_account_mutation(
            f"place futures {role.lower()} protection",
            symbol=snapshot.intent.symbol,
            side=side.value,
        )
        trade_api = getattr(self._rest_api, "_tradeApi", None)
        if trade_api is None or not hasattr(trade_api, "new_algo_order"):
            raise RequestUnknown("conditional-order API is unavailable")
        try:
            trade_api.new_algo_order(
                algo_type="CONDITIONAL",
                symbol=snapshot.intent.symbol,
                side=side.value,
                type=order_type,
                quantity=str(snapshot.filled_quantity),
                trigger_price=str(trigger_price),
                position_side=snapshot.intent.position_side.value,
                client_algo_id=client_order_id,
            )
        except Exception as exc:
            raise RequestUnknown("conditional-order outcome is unknown") from exc

    def _history(self, symbol: str) -> list[Any]:
        try:
            response = self._rest_api.query_all_algo_orders(
                symbol=symbol,
                limit=100,
            )
        except Exception as exc:
            raise RequestUnknown("conditional-order query failed") from exc
        return BinanceFuturesAdapter._rows(response, "conditional-order query")

    def _match(self, rows: list[Any], client_order_id: str) -> dict[str, Any] | None:
        matches = [
            BinanceFuturesAdapter._mapping(row, "conditional order")
            for row in rows
            if self._client_id(row) == client_order_id
        ]
        if len(matches) > 1:
            raise ResponseShapeError("conditional-order identity is ambiguous")
        return matches[0] if matches else None

    def _validate_algo(
        self,
        row: dict[str, Any],
        *,
        snapshot: ExecutionSnapshot,
        role: str,
    ) -> tuple[str, str, str | None]:
        if role not in {"STOP", "TAKE_PROFIT"}:
            raise ResponseShapeError("unknown protection role")
        identity = row.get("algoId", row.get("algo_id"))
        if type(identity) not in (str, int) or str(identity) in ("", "0"):
            raise ResponseShapeError("protection order is missing algo identity")
        if row.get("closePosition", row.get("close_position")) is not False:
            raise ResponseShapeError(
                "position-wide protection cannot prove owned quantity"
            )
        if not isinstance(row.get("reduceOnly", row.get("reduce_only")), bool):
            raise ResponseShapeError("missing or malformed protection reduction flag")
        expected_type = "STOP_MARKET" if role == "STOP" else "TAKE_PROFIT_MARKET"
        expected_side = self._opposite_side(snapshot.intent.side).value
        values = {
            "symbol": row.get("symbol"),
            "side": row.get("side"),
            "position_side": row.get("positionSide", row.get("position_side")),
            "order_type": row.get("orderType", row.get("type")),
        }
        if values != {
            "symbol": snapshot.intent.symbol,
            "side": expected_side,
            "position_side": snapshot.intent.position_side.value,
            "order_type": expected_type,
        }:
            raise ResponseShapeError("conditional-order protection fields do not match")
        quantity = self._decimal(
            row.get("quantity", row.get("origQty", row.get("orig_qty"))),
            "protection quantity",
        )
        trigger = self._decimal(
            row.get("triggerPrice", row.get("trigger_price")),
            "protection trigger price",
        )
        if quantity != snapshot.filled_quantity:
            raise ResponseShapeError(
                "conditional-order protection quantity does not match"
            )
        if trigger != self._expected_trigger(snapshot, role):
            raise ResponseShapeError("conditional-order trigger price does not match")
        status = row.get("algoStatus", row.get("status"))
        if not isinstance(status, str) or not status:
            raise ResponseShapeError("conditional-order status is missing")
        actual = row.get("actualOrderId", row.get("actual_order_id"))
        if actual is not None and type(actual) not in (str, int):
            raise ResponseShapeError("invalid protection trigger identity")
        return (
            str(identity),
            status.upper(),
            None if actual in (None, "", "0", 0) else str(actual),
        )

    def _expected_trigger(
        self,
        snapshot: ExecutionSnapshot,
        role: str,
    ) -> Decimal:
        long = snapshot.intent.position_side is PositionSide.LONG
        if snapshot.intent.side is not (OrderSide.BUY if long else OrderSide.SELL):
            raise ResponseShapeError("entry direction conflicts with position side")
        rules = self._futures.get_symbol_rules(snapshot.intent.symbol)
        above_entry = long == (role == "TAKE_PROFIT")
        distance = self._stop_loss_ratio if role == "STOP" else self._take_profit_ratio
        multiplier = Decimal(1) + distance if above_entry else Decimal(1) - distance
        if multiplier <= 0:
            raise ResponseShapeError("protection trigger must be positive")
        trigger = rules.floor_price(snapshot.average_price * multiplier)
        if trigger <= 0 or (
            trigger <= snapshot.average_price
            if above_entry
            else trigger >= snapshot.average_price
        ):
            raise ResponseShapeError("rounded trigger is on the wrong side of entry")
        return trigger

    @staticmethod
    def _opposite_side(side: OrderSide) -> OrderSide:
        return OrderSide.SELL if side is OrderSide.BUY else OrderSide.BUY

    @staticmethod
    def _client_id(row: Any) -> str | None:
        data = BinanceFuturesAdapter._mapping(row, "conditional order")
        value = data.get("clientAlgoId", data.get("client_algo_id"))
        return value if isinstance(value, str) and value else None

    @staticmethod
    def _decimal(value: Any, field: str) -> Decimal:
        try:
            result = Decimal(str(value))
        except Exception as exc:
            raise ResponseShapeError(f"{field} is missing or invalid") from exc
        if not result.is_finite() or result <= 0:
            raise ResponseShapeError(f"{field} must be finite and positive")
        return result
