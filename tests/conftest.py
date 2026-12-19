# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Juan Domingo Martín
import pytest

from wirecall.testing import MockTransport, fake_clock


@pytest.fixture
def mock():
    return MockTransport()


@pytest.fixture
def clock():
    with fake_clock() as clock:
        yield clock
