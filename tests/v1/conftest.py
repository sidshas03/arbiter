import pytest

try:
    import sklearn  # noqa: F401
except ImportError:
    pytest.skip("v1 tests need scikit-learn (pip install '.[legacy]')", allow_module_level=True)
