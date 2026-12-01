"""Optional native matching engines with the Python matching API."""

import ctypes as C
from functools import lru_cache
import os
from pathlib import Path
import struct
import sys

from .engine import ExecutionResult, MatchingEngine, Order, Trade, require_integer


_COMMAND = struct.Struct("<qqqII")
_SIDES = ("buy", "sell")
_POLICIES = ("GTC", "IOC", "FOK", "POST_ONLY")
_SUBMIT, _REST, _CANCEL, _REPLACE = range(4)
_MIN, _MAX = -(1 << 63), (1 << 63) - 1
ENGINE_VERSIONS = (6, 7, 8)


class _Result(C.Structure):
    _fields_ = [
        ("filled", C.c_int64), ("remaining", C.c_int64), ("resting", C.c_int64),
        ("trade_end", C.c_uint64), ("status", C.c_uint32), ("padding", C.c_uint32),
    ]


class _Fill(C.Structure):
    _fields_ = [
        ("maker", C.c_int64), ("taker", C.c_int64), ("price", C.c_int64),
        ("quantity", C.c_int64), ("side", C.c_uint32), ("padding", C.c_uint32),
    ]


class _Row(C.Structure):
    _fields_ = [
        ("id", C.c_int64), ("price", C.c_int64), ("quantity", C.c_int64),
        ("low", C.c_uint64), ("high", C.c_uint64),
        ("side", C.c_uint32), ("padding", C.c_uint32),
    ]


@lru_cache(maxsize=None)
def _library(path):
    if sys.byteorder != "little":
        raise RuntimeError("native engine requires a little-endian host")
    lib = C.CDLL(str(path))
    pointer = C.c_void_p
    methods = {
        "create": (pointer, C.c_uint),
        "destroy": (None, pointer),
        "run": (C.c_int, pointer, pointer, C.c_size_t, pointer),
        "results": (C.POINTER(_Result), pointer),
        "fills": (C.POINTER(_Fill), pointer),
        "fill_count": (C.c_size_t, pointer),
        "export_rows": (C.c_int, pointer, C.c_uint, C.c_int64),
        "rows": (C.POINTER(_Row), pointer),
        "row_count": (C.c_size_t, pointer),
    }
    for name, (result, *args) in methods.items():
        function = getattr(lib, f"qb_{name}")
        function.restype = result
        function.argtypes = args
    return lib


def _path(library):
    if library is None:
        filename = "matching.dll" if os.name == "nt" else "matching.so"
        library = Path(__file__).resolve().parents[2] / "build" / "native" / filename
    return Path(library).resolve()


def _i64(value):
    return type(value) is int and _MIN <= value <= _MAX


def _positive(value):
    return _i64(value) and value > 0


class BatchResults:
    """Borrowed results, valid until the book processes another command."""

    def __init__(self, engine, buffer, count, offset):
        self._engine = engine
        self._generation = engine._generation
        self._buffer = buffer
        self._count = count
        self._offset = offset

    def _check(self):
        engine = self._engine
        if not engine._book or engine._generation != self._generation:
            raise RuntimeError("batch results have expired")
        return engine

    @property
    def fill_count(self):
        engine = self._check()
        return engine._lib.qb_fill_count(engine._book)

    def __len__(self):
        return self._count

    def __getitem__(self, index):
        if not 0 <= index < self._count:
            raise IndexError(index)
        engine = self._check()
        order_id, price, quantity, operation, flags = _COMMAND.unpack_from(
            self._buffer, (self._offset + index) * _COMMAND.size,
        )
        rows = engine._lib.qb_results(engine._book)
        start = rows[index - 1].trade_end if index else 0
        result = engine._result(rows[index], start, order_id)
        if operation == _CANCEL:
            return result.filled_quantity
        if operation == _REST:
            return Order(order_id, _SIDES[flags & 1], quantity, price)
        return result


class NativeMatchingEngine:
    """V7 (ordered maps) or V8 (bitmap levels and paged ID index).

    The ordinary Python API accepts the same inputs as MatchingEngine. Inputs
    outside the native representation move the book once to that implementation.
    A book has one writer. Callers must serialize access to a shared instance.
    """

    def __init__(self, version=8, library=None):
        if version not in (7, 8):
            raise ValueError("native version must be 7 or 8")
        self._lib = _library(_path(library))
        self._book = self._lib.qb_create(version)
        if not self._book:
            raise MemoryError("could not create native book")
        self._reference = None
        self._command = C.create_string_buffer(_COMMAND.size)
        self._generation = 0

    def close(self):
        if self._book:
            self._lib.qb_destroy(self._book)
            self._book = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def __del__(self):
        if getattr(self, "_book", None):
            self.close()

    def _rows(self, kind, value=-1):
        if not self._book:
            raise RuntimeError("native book is closed")
        if self._lib.qb_export_rows(self._book, kind, value):
            raise RuntimeError("native book export failed")
        rows = self._lib.qb_rows(self._book)
        return (rows[i] for i in range(self._lib.qb_row_count(self._book)))

    def _migrate(self):
        if self._reference is None:
            book = MatchingEngine()
            for row in self._rows(1):
                book.add_resting(row.id, _SIDES[row.side], row.quantity, row.price)
            book._seen.update(row.id for row in self._rows(2))
            self._reference = book
            self.close()
        return self._reference

    def _run(self, buffer, count, offset=0, latency=None):
        if not self._book:
            raise RuntimeError("native book is closed")
        self._generation += 1
        if self._lib.qb_run(self._book, C.byref(buffer, offset * _COMMAND.size), count, latency):
            raise RuntimeError("native command processing failed")

    def run_packed(self, buffer, count, offset=0):
        """Process little-endian 32-byte command records in their input order."""
        if not isinstance(buffer, C.Array) or buffer._type_ not in (C.c_char, C.c_ubyte):
            raise TypeError("packed commands require a ctypes byte array")
        if (type(count) is not int or type(offset) is not int or count < 0 or offset < 0
                or (offset + count) * _COMMAND.size > len(buffer)):
            raise ValueError("packed command range is outside the buffer")
        self._run(buffer, count, offset)
        return BatchResults(self, buffer, count, offset)

    def _result(self, result, start, order_id):
        if result.status == 1:
            raise ValueError("order_id has already been used")
        if result.status == 2:
            raise KeyError(order_id)
        if result.status == 3:
            raise ValueError("quantity exceeds resting order")
        if result.status == 4:
            raise ValueError("post-only order would cross")
        if result.status:
            raise RuntimeError("invalid native command")
        trades = self._lib.qb_fills(self._book) if result.trade_end > start else ()
        fills = tuple(
            Trade(fill.maker, fill.taker, fill.price, fill.quantity, _SIDES[fill.side])
            for fill in (trades[i] for i in range(start, result.trade_end))
        )
        return ExecutionResult(
            fills, result.filled, result.remaining, result.resting,
            result.remaining - result.resting,
        )

    def _one(self, order_id, price, quantity, operation, flags=0):
        _COMMAND.pack_into(self._command, 0, order_id, price, quantity, operation, flags)
        self._run(self._command, 1)
        return self._result(self._lib.qb_results(self._book)[0], 0, order_id)

    def submit(self, order_id, side, quantity, price=None, *, time_in_force="GTC"):
        if (self._reference is None and _i64(order_id) and _positive(quantity)
                and (price is None or _positive(price))
                and type(side) is str and side in _SIDES and type(time_in_force) is str):
            policy = time_in_force.upper()
            if policy in _POLICIES and (price is not None or policy in _POLICIES[:2]):
                flags = _SIDES.index(side) | (_POLICIES.index(policy) << 1)
                return self._one(order_id, price or 0, quantity, _SUBMIT, flags)
        return self._migrate().submit(order_id, side, quantity, price, time_in_force=time_in_force)

    def add_resting(self, order_id, side, quantity, price):
        if (self._reference is None and _i64(order_id) and _positive(quantity)
                and _positive(price) and type(side) is str and side in _SIDES):
            self._one(order_id, price, quantity, _REST, _SIDES.index(side))
            return Order(order_id, side, quantity, price)
        return self._migrate().add_resting(order_id, side, quantity, price)

    seed = add_resting

    def order(self, order_id):
        if self._reference is None and _i64(order_id):
            row = next(self._rows(3, order_id), None)
            return Order(row.id, _SIDES[row.side], row.quantity, row.price) if row is not None else None
        return self._migrate().order(order_id)

    def cancel(self, order_id, quantity=None):
        if self._reference is None and _i64(order_id) and (quantity is None or _positive(quantity)):
            return self._one(order_id, 0, quantity or 0, _CANCEL).filled_quantity
        return self._migrate().cancel(order_id, quantity)

    def execute_resting(self, order_id, quantity):
        require_integer(quantity, "quantity", minimum=1)
        return self.cancel(order_id, quantity)

    def replace(self, order_id, quantity, price=None):
        if (self._reference is None and _i64(order_id) and _positive(quantity)
                and (price is None or _positive(price))):
            return self._one(order_id, price or 0, quantity, _REPLACE)
        return self._migrate().replace(order_id, quantity, price)

    def snapshot(self, depth=None):
        if self._reference is not None:
            return self._reference.snapshot(depth)
        if depth is not None:
            require_integer(depth, "depth", minimum=0)
        bids, asks = [], []
        sides = (bids, asks)
        for row in self._rows(0, -1 if depth is None else min(depth, _MAX)):
            sides[row.side].append((row.price, (row.high << 64) | row.low))
        return {"bids": tuple(bids), "asks": tuple(asks)}


def create_matching_engine(version=6):
    """Select the Python reference or an optional native backend."""
    if version == 6:
        return MatchingEngine()
    return NativeMatchingEngine(version)
