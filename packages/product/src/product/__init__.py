"""Satış Kiti API için Python istemcisi.

    from product import Product
    kit = Product().kit("https://www.hepsiburada.com/...")   # anahtar yoksa demo modu
"""
from .client import (
    DEFAULT_BASE_URL,
    AsyncProduct,
    Product,
    ProductError,
    summarize,
)

__all__ = ["Product", "AsyncProduct", "ProductError", "summarize", "DEFAULT_BASE_URL"]
__version__ = "0.1.0"
