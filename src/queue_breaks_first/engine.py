"""Integer-price FIFO book. Historical inserts deliberately skip matching."""

from bisect import bisect_left, insort
from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice


_PRICE_SIGN = {"buy": 1, "sell": -1}


def require_integer(value, name, minimum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")


@dataclass(frozen=True)
class Order:
    order_id: int
    side: str
    quantity: int
    price: int


@dataclass(frozen=True, slots=True)
class Trade:
    maker_order_id: int
    taker_order_id: int
    price: int
    quantity: int
    maker_side: str

    def __init__(
        self, maker_order_id: int, taker_order_id: int, price: int, quantity: int, maker_side: str
    ):
        _SET_TRADE_MAKER_ID(self, maker_order_id)
        _SET_TRADE_TAKER_ID(self, taker_order_id)
        _SET_TRADE_PRICE(self, price)
        _SET_TRADE_QUANTITY(self, quantity)
        _SET_TRADE_MAKER_SIDE(self, maker_side)

    def __setstate__(self, state):
        # Older Trade objects were pickled with a dictionary of fields.
        if isinstance(state, dict):
            self.__init__(**state)
        else:
            self.__init__(*state)


# Direct slot setters keep the hot constructor from looking up each field by name.
_SET_TRADE_MAKER_ID = Trade.maker_order_id.__set__
_SET_TRADE_TAKER_ID = Trade.taker_order_id.__set__
_SET_TRADE_PRICE = Trade.price.__set__
_SET_TRADE_QUANTITY = Trade.quantity.__set__
_SET_TRADE_MAKER_SIDE = Trade.maker_side.__set__


@dataclass(frozen=True)
class ExecutionResult:
    fills: tuple[Trade, ...]
    filled_quantity: int
    remaining_quantity: int
    resting_quantity: int
    cancelled_quantity: int


@dataclass(slots=True)
class _RestingOrder:
    order_id: int
    side: str
    quantity: int
    price: int

    def view(self) -> Order:
        return Order(self.order_id, self.side, self.quantity, self.price)


class _PriceLevel:
    __slots__ = ("orders", "quantity")

    def __init__(self):
        self.orders: OrderedDict[int, _RestingOrder] = OrderedDict()
        self.quantity = 0


class MatchingEngine:
    """Single instrument, maker-price execution and unique lifetime order IDs.

    Prices and quantities are positive integers. Market orders are IOC; limit
    orders accept GTC, IOC, FOK and POST_ONLY. Remaining quantity is the unfilled
    quantity, split between resting and cancelled quantities. Replacements keep
    their ID, but increasing size or changing price loses FIFO priority.
    """

    def __init__(self):
        self._levels: dict[str, dict[int, _PriceLevel]] = {"buy": {}, "sell": {}}
        # Sorted bid prices and negated ask prices put each best level at the end.
        self._price_keys: dict[str, list[int]] = {"buy": [], "sell": []}
        # Both indexes share each mutable internal order.
        self._orders: dict[int, _RestingOrder] = {}
        self._seen: set[int] = set()

    def _validate(self, order_id, side, quantity, price):
        require_integer(order_id, "order_id")
        if side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        require_integer(quantity, "quantity", minimum=1)
        if price is not None:
            require_integer(price, "price", minimum=1)

    def _rest(self, order_id, side, quantity, price):
        levels = self._levels[side]
        level = levels.get(price)
        if level is None:
            level = levels[price] = _PriceLevel()
            insort(self._price_keys[side], _PRICE_SIGN[side] * price)
        order = self._orders[order_id] = _RestingOrder(order_id, side, quantity, price)
        level.orders[order_id] = order
        level.quantity += quantity
        return order

    def _reduce(self, order, quantity):
        levels = self._levels[order.side]
        level = levels[order.price]
        level.quantity -= quantity
        remaining = order.quantity - quantity
        if remaining:
            order.quantity = remaining
            return

        del level.orders[order.order_id]
        del self._orders[order.order_id]
        if not level.orders:
            del levels[order.price]
            keys = self._price_keys[order.side]
            key = _PRICE_SIGN[order.side] * order.price
            if keys[-1] == key:
                keys.pop()
            else:
                keys.pop(bisect_left(keys, key))

    def _can_fill(self, maker_side, quantity, limit_key):
        levels = self._levels[maker_side]
        sign = _PRICE_SIGN[maker_side]
        for key in reversed(self._price_keys[maker_side]):
            if key < limit_key:
                break
            quantity -= levels[sign * key].quantity
            if quantity <= 0:
                return True
        return False

    def _submit(self, order_id, side, quantity, price, time_in_force):
        maker_side = "sell" if side == "buy" else "buy"
        keys = self._price_keys[maker_side]
        sign = _PRICE_SIGN[maker_side]
        limit_key = None if price is None else sign * price
        if time_in_force == "POST_ONLY" and keys and keys[-1] >= limit_key:
            raise ValueError("post-only order would cross")
        self._seen.add(order_id)
        if time_in_force == "FOK" and not self._can_fill(maker_side, quantity, limit_key):
            return ExecutionResult(
                fills=(),
                filled_quantity=0,
                remaining_quantity=quantity,
                resting_quantity=0,
                cancelled_quantity=quantity,
            )
        remaining = quantity
        fills = []
        maker_levels = self._levels[maker_side]
        orders_by_id = self._orders
        while remaining and keys:
            best_key = keys[-1]
            if limit_key is not None and best_key < limit_key:
                break
            maker_price = sign * best_key
            level = maker_levels[maker_price]
            queue = level.orders
            makers = queue.values()
            if remaining >= level.quantity:
                # The whole queue leaves the book, so retire it in one step.
                for maker in makers:
                    fills.append(Trade(maker.order_id, order_id, maker_price, maker.quantity, maker_side))
                    del orders_by_id[maker.order_id]
                remaining -= level.quantity
                del maker_levels[maker_price]
                keys.pop()
                continue

            level.quantity -= remaining
            while remaining:
                maker = next(iter(makers))
                maker_id = maker.order_id
                if remaining < maker.quantity:
                    fills.append(Trade(maker_id, order_id, maker_price, remaining, maker_side))
                    maker.quantity -= remaining
                    remaining = 0
                    break
                fills.append(Trade(maker_id, order_id, maker_price, maker.quantity, maker_side))
                del queue[maker_id]
                del orders_by_id[maker_id]
                remaining -= maker.quantity
        can_rest = price is not None and time_in_force in ("GTC", "POST_ONLY")
        resting = remaining if can_rest else 0
        if resting:
            self._rest(order_id, side, resting, price)
        filled = quantity - remaining
        cancelled = remaining - resting
        return ExecutionResult(tuple(fills), filled, remaining, resting, cancelled)

    def submit(
        self,
        order_id: int,
        side: str,
        quantity: int,
        price: int | None = None,
        *,
        time_in_force: str = "GTC",
    ) -> ExecutionResult:
        self._validate(order_id, side, quantity, price)
        if order_id in self._seen:
            raise ValueError("order_id has already been used")
        if not isinstance(time_in_force, str):
            raise TypeError("time_in_force must be a string")
        time_in_force = time_in_force.upper()
        if time_in_force not in ("GTC", "IOC", "FOK", "POST_ONLY"):
            raise ValueError("unsupported time_in_force")
        if price is None:
            if time_in_force in ("FOK", "POST_ONLY"):
                raise ValueError("market orders support IOC only")
            time_in_force = "IOC"
        return self._submit(order_id, side, quantity, price, time_in_force)

    def add_resting(self, order_id: int, side: str, quantity: int, price: int) -> Order:
        """Insert without crossing checks, for reconstructing historical books."""
        self._validate(order_id, side, quantity, price)
        if price is None:
            raise ValueError("resting order requires a price")
        if order_id in self._seen:
            raise ValueError("order_id has already been used")
        self._seen.add(order_id)
        return self._rest(order_id, side, quantity, price).view()

    seed = add_resting

    def order(self, order_id: int) -> Order | None:
        require_integer(order_id, "order_id")
        order = self._orders.get(order_id)
        return order.view() if order is not None else None

    def cancel(self, order_id: int, quantity: int | None = None) -> int:
        require_integer(order_id, "order_id")
        if quantity is not None:
            require_integer(quantity, "quantity", minimum=1)
        if order_id not in self._orders:
            raise KeyError(order_id)
        order = self._orders[order_id]
        removed = order.quantity if quantity is None else quantity
        if removed > order.quantity:
            raise ValueError("quantity exceeds resting order")
        self._reduce(order, removed)
        return removed

    def execute_resting(self, order_id: int, quantity: int) -> int:
        """Apply a reported execution to its exact historical maker order."""
        require_integer(quantity, "quantity", minimum=1)
        return self.cancel(order_id, quantity)

    def replace(self, order_id: int, quantity: int, price: int | None = None) -> ExecutionResult:
        require_integer(order_id, "order_id")
        require_integer(quantity, "quantity", minimum=1)
        if price is not None:
            require_integer(price, "price", minimum=1)
        if order_id not in self._orders:
            raise KeyError(order_id)
        old = self._orders[order_id]
        new_price = old.price if price is None else price
        if new_price == old.price and quantity <= old.quantity:
            self._reduce(old, old.quantity - quantity)
            return ExecutionResult(
                fills=(),
                filled_quantity=0,
                remaining_quantity=quantity,
                resting_quantity=quantity,
                cancelled_quantity=0,
            )
        self._reduce(old, old.quantity)
        return self._submit(order_id, old.side, quantity, new_price, "GTC")

    def snapshot(self, depth: int | None = None) -> dict:
        if depth is not None:
            require_integer(depth, "depth", minimum=0)
        snapshot = {}
        for name, side in (("bids", "buy"), ("asks", "sell")):
            keys = self._price_keys[side]
            sign = _PRICE_SIGN[side]
            levels = self._levels[side]
            count = len(keys) if depth is None else min(depth, len(keys))
            visible = []
            for key in islice(reversed(keys), count):
                price = sign * key
                visible.append((price, levels[price].quantity))
            snapshot[name] = tuple(visible)
        return snapshot
