"""Komut satırı: product kit <url> | product get <id> | product sample | product pdf <id>"""
from __future__ import annotations

import argparse
import json
import sys

from .client import Product, ProductError, summarize


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="product", description="Satış Kiti API istemcisi")
    p.add_argument("--api-key", default=None, help="yoksa PRODUCT_API_KEY; o da yoksa demo modu")
    p.add_argument("--base-url", default=None, help="yoksa PRODUCT_API_URL")
    p.add_argument("--raw", action="store_true", help="özet yerine ham JSON")
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("kit", help="ürün linkinden kit üret ve bekle")
    k.add_argument("url")
    k.add_argument("--until", choices=["text", "done"], default="text")
    k.add_argument("--no-media", action="store_true")
    k.add_argument("--no-wait", action="store_true")
    g = sub.add_parser("get", help="kit durumunu getir")
    g.add_argument("id")
    sub.add_parser("sample", help="örnek kit (anahtar gerekmez)")
    sub.add_parser("list", help="anahtarınızla oluşturulan kitler")
    sub.add_parser("info", help="API bilgisi ve mod")
    d = sub.add_parser("pdf", help="kiti PDF olarak indir")
    d.add_argument("id")
    d.add_argument("-o", "--out", default=None)
    a = p.parse_args(argv)

    out = (lambda j: _print(j)) if a.raw else None
    with Product(a.api_key, a.base_url) as c:
        show = out or (lambda j: _print(summarize(j, c.base_url)))
        try:
            if c.demo and a.cmd in ("kit", "sample"):
                print("· demo modu (API anahtarı yok): örnek kit döner", file=sys.stderr)
            if a.cmd == "kit":
                job = c.create_kit(a.url, media=not a.no_media)
                print(f"· başladı: {c.kit_url(job['id'])}", file=sys.stderr)
                if not a.no_wait:
                    job = c.wait(job["id"], until=a.until,
                                 on_event=lambda e: print(f"  {e.get('stage')}", file=sys.stderr))
                show(job)
            elif a.cmd == "get":
                show(c.get_kit(a.id))
            elif a.cmd == "sample":
                show(c.sample())
            elif a.cmd == "list":
                _print(c.list_kits())
            elif a.cmd == "info":
                _print(c.info())
            elif a.cmd == "pdf":
                path = a.out or f"satis-kiti-{a.id}.pdf"
                with open(path, "wb") as f:
                    f.write(c.pdf(a.id))
                print(path)
        except ProductError as e:
            print(f"Hata {e.status}: {e.message}", file=sys.stderr)
            return 1
        except TimeoutError as e:
            print(str(e), file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
