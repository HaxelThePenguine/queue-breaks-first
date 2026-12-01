import os
from pathlib import Path

import pytest

from queue_breaks_first.native import ENGINE_VERSIONS, NativeMatchingEngine, create_matching_engine


def pytest_addoption(parser):
    parser.addoption("--require-native", action="store_true", help="fail if the V7/V8 library is missing")


@pytest.fixture(scope="session")
def native_library(pytestconfig):
    name = "matching.dll" if os.name == "nt" else "matching.so"
    library = Path(__file__).resolve().parents[1] / "build" / "native" / name
    if library.is_file():
        return library
    if pytestconfig.getoption("--require-native"):
        pytest.fail("build the native library with python scripts/build_native.py")
    return None


@pytest.fixture(params=ENGINE_VERSIONS, ids=lambda version: f"V{version}")
def engine_version(request, native_library):
    if request.param != 6 and native_library is None:
        pytest.skip("native library missing; run python scripts/build_native.py")
    return request.param


@pytest.fixture
def book(engine_version):
    engine = create_matching_engine(engine_version)
    try:
        yield engine
    finally:
        if isinstance(engine, NativeMatchingEngine):
            engine.close()
