from __future__ import annotations

from decimal import Decimal

import pytest

from promptperp.domain import (
    OrderSide,
    PositionSide,
    RequestUnknown,
    ResponseShapeError,
)
from promptperp.exchange import BinanceAccountEventReader


class Response:
    def __init__(self, value):
        self.value = value

    def data(self):
        return self.value


class RestApi:
    def __init__(self):
        self.trade_calls = []
        self.income_calls = []

    def account_trade_list(self, **kwargs):
        self.trade_calls.append(kwargs)
        return Response(
            [
                {
                    "symbol": "BTCUSDT",
                    "id": 7,
                    "orderId": 42,
                    "time": 1_700_000_000_000,
                    "side": "BUY",
                    "positionSide": "LONG",
                    "qty": "0.25",
                    "price": "50000",
                    "realizedPnl": "12.5",
                    "commission": "0.25",
                    "commissionAsset": "USDT",
                }
            ]
        )

    def get_income_history(self, **kwargs):
        self.income_calls.append(kwargs)
        return Response(
            [
                {
                    "symbol": "BTCUSDT",
                    "incomeType": "FUNDING_FEE",
                    "income": "-0.5",
                    "asset": "USDT",
                    "time": 1_700_000_100_000,
                    "tranId": 99,
                }
            ]
        )


def test_reader_normalizes_trade_and_funding_without_mutation_calls():
    rest_api = RestApi()
    reader = BinanceAccountEventReader(rest_api=rest_api)

    trades = reader.list_trades(
        symbol="btcusdt",
        start_ms=1_700_000_000_000,
        end_ms=1_700_000_200_000,
    )
    fills = reader.list_fills(
        symbol="btcusdt",
        start_ms=1_700_000_000_000,
        end_ms=1_700_000_200_000,
    )
    funding = reader.list_funding(
        start_ms=1_700_000_000_000,
        end_ms=1_700_000_200_000,
    )

    assert trades[0].event_id == "binance:trade:BTCUSDT:7"
    assert trades[0].realized_pnl == Decimal("12.5")
    assert fills[0].event_id == "binance:fill:BTCUSDT:7"
    assert fills[0].fill.side is OrderSide.BUY
    assert fills[0].fill.position_side is PositionSide.LONG
    assert fills[0].fill.quantity == Decimal("0.25")
    assert fills[0].fill.price == Decimal("50000")
    assert fills[0].realized_pnl == Decimal("12.5")
    assert funding[0].event_id == "binance:funding:99"
    assert funding[0].amount == Decimal("-0.5")
    assert rest_api.trade_calls[0]["symbol"] == "BTCUSDT"
    assert rest_api.income_calls[0]["income_type"] == "FUNDING_FEE"


def test_reader_rejects_non_usdt_commission():
    rest_api = RestApi()
    original = rest_api.account_trade_list

    def non_usdt(**kwargs):
        response = original(**kwargs)
        response.value[0]["commissionAsset"] = "BNB"
        return response

    rest_api.account_trade_list = non_usdt

    with pytest.raises(Exception, match="non-USDT commission"):
        BinanceAccountEventReader(rest_api=rest_api).list_trades(
            symbol="BTCUSDT",
            start_ms=1_700_000_000_000,
            end_ms=1_700_000_200_000,
        )


def test_reader_blocks_rows_outside_requested_window():
    with pytest.raises(ResponseShapeError, match="outside"):
        BinanceAccountEventReader(rest_api=RestApi()).list_trades(
            symbol="BTCUSDT",
            start_ms=1_700_000_100_000,
            end_ms=1_700_000_200_000,
        )


@pytest.mark.parametrize("method", ["list_trades", "list_fills"])
def test_trade_paging_does_not_assume_the_full_page_is_oldest(method):
    rest = RestApi()
    row = rest.account_trade_list().value[0]
    rows = [dict(row, id=i, time=i) for i in (4, 3, 2, 1)]

    def newest_first(*, symbol, start_time, end_time, limit):
        return Response(
            [r for r in rows if start_time <= r["time"] <= end_time][:limit]
        )

    rest.account_trade_list = newest_first
    reader = BinanceAccountEventReader(rest_api=rest)
    reader.MAX_PAGE_SIZE = 3
    query = getattr(reader, method)
    with pytest.raises(RequestUnknown, match="read limit"):
        query(symbol="BTCUSDT", start_ms=1, end_ms=4, max_reads=2)
    events = query(symbol="BTCUSDT", start_ms=1, end_ms=4, max_reads=3)
    assert [e.event_id.split(":")[-1] for e in events] == ["1", "2", "3", "4"]
    rows[0]["id"] = 3
    with pytest.raises(ResponseShapeError, match="duplicate"):
        query(symbol="BTCUSDT", start_ms=1, end_ms=4)


def test_reader_rejects_oversized_trade_window():
    with pytest.raises(ValueError, match="endpoint limit"):
        BinanceAccountEventReader(rest_api=RestApi()).list_trades(
            symbol="BTCUSDT",
            start_ms=0,
            end_ms=8 * 24 * 60 * 60 * 1000,
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("positionSide", "BOTH", "unsupported"),
        ("qty", "0", "quantity must be positive"),
        ("price", "0", "price must be positive"),
    ],
)
def test_reader_rejects_fills_that_cannot_be_safely_attributed(field, value, message):
    rest_api = RestApi()
    original = rest_api.account_trade_list

    def invalid_fill(**kwargs):
        response = original(**kwargs)
        response.value[0][field] = value
        return response

    rest_api.account_trade_list = invalid_fill

    with pytest.raises(ResponseShapeError, match=message):
        BinanceAccountEventReader(rest_api=rest_api).list_fills(
            symbol="BTCUSDT",
            start_ms=1_700_000_000_000,
            end_ms=1_700_000_200_000,
        )


class FundingPages:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []

    def get_income_history(self, *, start_time, end_time, page, limit, income_type):
        assert income_type == "FUNDING_FEE" and page == 1
        self.queries.append((start_time, end_time))
        return Response(
            [r for r in self.rows if start_time <= r["time"] <= end_time][:limit]
        )


def funding_reader():
    row = RestApi().get_income_history().value[0]
    rest = FundingPages([{**row, "time": t, "tranId": t} for t in (1, 2, 3, 4)])
    reader = BinanceAccountEventReader(rest_api=rest)
    reader.MAX_PAGE_SIZE = 3
    return reader, rest


def test_full_funding_page_splits_at_exact_adjacent_milliseconds():
    reader, rest = funding_reader()
    values = reader.list_funding(start_ms=1, end_ms=4, max_reads=3)
    assert [v.transaction_id for v in values] == ["1", "2", "3", "4"]
    assert rest.queries == [(1, 4), (1, 2), (3, 4)]


@pytest.mark.parametrize(
    "scenario",
    ["budget", "duplicate", "saturated", "outside", "changed", "missing", "timeout"],
)
def test_unproven_funding_window_never_returns_partial_results(scenario):
    reader, rest = funding_reader()
    original = rest.get_income_history

    def unstable(**kwargs):
        result = original(**kwargs)
        if len(rest.queries) == 2:
            if scenario == "changed":
                result.value[0] = {**result.value[0], "income": "9"}
            if scenario == "missing":
                result.value.pop(0)
            if scenario == "outside":
                result.value[0] = {**result.value[0], "time": 3}
            if scenario == "timeout":
                raise TimeoutError()
        return result

    rest.get_income_history = unstable
    if scenario == "duplicate":
        rest.rows[1] = rest.rows[0]
    if scenario == "saturated":
        rest.rows = [{**r, "time": 1} for r in rest.rows]
    with pytest.raises(RequestUnknown):
        reader.list_funding(
            start_ms=1,
            end_ms=1 if scenario == "saturated" else 4,
            max_reads=2 if scenario == "budget" else 3,
        )
    assert len(rest.queries) <= (
        1 if scenario in {"saturated", "budget", "duplicate"} else 3
    )


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"clientAlgoId": "foreign"},
        {"algoId": 8},
        {"actualOrderId": False},
        {"actualOrderId": -1},
        {"symbol": "ETHUSDT"},
        {"timeout": True},
    ],
)
def test_known_algo_recovery_uses_one_exact_read_without_fallback(change):
    class Rest:
        calls = []

        def query_algo_order(self, **kwargs):
            self.calls.append(kwargs)
            if "timeout" in change:
                raise TimeoutError()
            return Response(
                dict(
                    {
                        "symbol": "BTCUSDT",
                        "clientAlgoId": "exit",
                        "algoId": 7,
                        "actualOrderId": "9",
                    },
                    **change,
                )
            )

        def query_all_algo_orders(self, **kwargs):
            pytest.fail("no broad history retry")

    rest = Rest()
    reader = BinanceAccountEventReader(rest_api=rest)

    def resolve():
        return reader.resolve_algo_order(
            symbol="BTCUSDT", client_order_id="exit", algo_id="7"
        )

    if change:
        with pytest.raises(RequestUnknown):
            resolve()
    else:
        assert resolve() == ("7", "9")
    assert rest.calls == [{"algo_id": 7}]


def test_unbound_algo_requires_unique_symbol_scoped_match():
    rest = RestApi()
    rows = [
        {"symbol": "BTCUSDT", "clientAlgoId": "exit", "algoId": 7, "actualOrderId": 0}
    ]
    rest.query_all_algo_orders = lambda **kw: Response(rows)
    reader = BinanceAccountEventReader(rest_api=rest)

    def resolve():
        return reader.resolve_algo_order(
            symbol="BTCUSDT", client_order_id="exit", algo_id=None
        )

    assert resolve() == ("7", None)
    rows.append(rows[0])
    with pytest.raises(ResponseShapeError):
        resolve()
    rows.pop()
    rows[0]["symbol"] = "ETHUSDT"
    with pytest.raises(ResponseShapeError):
        resolve()
    rest.query_order = lambda **kw: Response(
        {"symbol": "ETHUSDT", "clientOrderId": "entry", "orderId": 11}
    )
    with pytest.raises(ResponseShapeError):
        reader.resolve_order(symbol="BTCUSDT", client_order_id="entry")
