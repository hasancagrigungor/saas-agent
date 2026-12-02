# productkit

Satış Kiti API için Python istemcisi, komut satırı aracı ve MCP sunucusu.
Ürün linkini verin; rakip fiyatları, müşteri şikâyet/övgüleri, satın alma öncesi soruları ve satışa hazır listing metnini alın.

> PyPI'da `product` adı başka bir projeye ait olduğu için paket **`productkit`** adıyla yayınlanır; içe aktarma adı `product`'tır.

## Kurulum

```bash
pip install productkit            # istemci + CLI
pip install "productkit[mcp]"     # + MCP sunucusu
```

## Demo modu (anahtar gerekmez)

API anahtarı vermezseniz istekler demo modunda çalışır: ücretli servis çağrılmaz, gerçek bir çalıştırmanın kayıtlı örnek kiti döner.

```python
from product import Product, summarize

p = Product(base_url="https://produck.tr")      # ya da PRODUCT_API_URL
print(summarize(p.sample(), p.base_url))
```

## Canlı mod

```python
p = Product(api_key="sk_live_...", base_url="https://produck.tr")   # ya da PRODUCT_API_KEY
job = p.kit("https://www.hepsiburada.com/...", until="text")      # ≈1-3 dk
print(summarize(job, p.base_url)["listing_copy"]["title"])
open("kit.pdf", "wb").write(p.pdf(job["id"]))
```

Asenkron: `AsyncProduct` aynı yöntemleri `await` ile sunar.

## CLI

```bash
product sample
product --api-key sk_live_... kit "https://www.trendyol.com/..." --until done
product get <kit_id>
product pdf <kit_id> -o kit.pdf
```

## MCP sunucusu

```bash
uvx --from "productkit[mcp]" product-mcp                    # stdio, demo modu
PRODUCT_API_KEY=sk_live_... PRODUCT_API_URL=https://produck.tr uvx --from "productkit[mcp]" product-mcp
```

Araçlar: `create_sales_kit`, `get_sales_kit`, `sample_sales_kit`, `list_sales_kits`; istem: `sales_kit`.

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "satis-kiti": {
      "command": "uvx",
      "args": ["--from", "productkit[mcp]", "product-mcp"],
      "env": { "PRODUCT_API_URL": "https://produck.tr", "PRODUCT_API_KEY": "" }
    }
  }
}
```

Uzak sürüm sunucunun `/mcp` adresindedir; claude.ai'de "özel bağlayıcı" olarak eklenebilir.
