"""The Catalog product list's search, shared with the files built from that list."""
from __future__ import annotations

from django.db.models import Q


def product_search_q(search: str) -> Q:
    """Products whose SKU, title or vendor contains ``search``."""
    return (
        Q(product__vendor_sku__icontains=search)
        | Q(marketplace_child_sku__icontains=search)
        | Q(marketplace_parent_sku__icontains=search)
        | Q(title__icontains=search)
        | Q(product__vendor__name__icontains=search)
        | Q(product__vendor__code__icontains=search)
    )
