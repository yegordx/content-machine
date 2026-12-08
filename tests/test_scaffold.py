"""Scaffold: all modules are in place and import."""

import importlib

import pytest

MODULES = ["core", "researcher", "brain", "producer", "studio", "distributor", "analytics"]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name: str) -> None:
    module = importlib.import_module(name)
    assert module.__doc__, f"{name}: the module has no description of its responsibility"
