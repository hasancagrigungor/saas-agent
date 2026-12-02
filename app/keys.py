"""Anahtar yönetimi CLI. Değer ekrana yazılmaz, terminal geçmişine girmez.

  python -m app.keys list
  python -m app.keys set WIRO_API_KEY          # değeri gizli sorar
  python -m app.keys set APIFY_TOKENS --label seyma   # her çağrı yeni token ekler
  python -m app.keys rm APIFY_TOKENS --suffix ab12    # son 4 hanesi ab12 olanı sil
  python -m app.keys rm FAL_KEY
"""
from __future__ import annotations

import argparse
import getpass
import sys

from . import keystore


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.keys")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    s = sub.add_parser("set")
    s.add_argument("name", help=", ".join(keystore.KNOWN_KEYS))
    s.add_argument("--label", default="", help="ör. hesabın sahibi")
    s.add_argument("--stdin", action="store_true", help="değeri stdin'den oku (script için)")
    r = sub.add_parser("rm")
    r.add_argument("name")
    r.add_argument("--suffix", default=None, help="çok değerlide sadece bu son 4 haneyi sil")
    a = p.parse_args(argv)

    try:
        if a.cmd == "list":
            rows = keystore.masked()
            have = {r["name"] for r in rows}
            for r in rows:
                print(f"  ✓ {r['name']:<16} {r['value']:<8} {r['label']:<10} {r['added']}")
            for name in keystore.KNOWN_KEYS:
                if name not in have:
                    print(f"  · {name:<16} (yok)")
            print(f"\nVeritabanı: {keystore.DEFAULT_DB}")
        elif a.cmd == "set":
            value = sys.stdin.readline() if a.stdin else getpass.getpass(f"{a.name.upper()} değeri: ")
            keystore.set_key(a.name, value, a.label)
            print(f"Kaydedildi: {a.name.upper()} …{value.strip()[-4:]}. Sunucuyu yeniden başlatın.")
        elif a.cmd == "rm":
            n = keystore.remove_key(a.name, a.suffix)
            print(f"{n} kayıt silindi.")
    except ValueError as e:
        print(f"Hata: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
