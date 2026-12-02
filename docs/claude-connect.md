# Satış Kiti'ni Claude'a bağlama

Canlı sunucu: `https://produck.tr` (yerelde `http://localhost:8000`).

## Modlar

| Mod | Ne zaman | Ne olur |
|---|---|---|
| **demo** | API anahtarı yok | Ücretli servis çağrılmaz, kayıtlı örnek kit (Stanley termos) döner. Yanıtta `mode: "demo"`. |
| **demo_live** | Anahtar yok + sunucuda `DEMO_LIVE=true` | Gerçek kit üretilir, IP başına `RATE_LIMIT_PER_HOUR` limiti. |
| **live** | `Authorization: Bearer sk_live_...` | Gerçek kit, anahtar başına saatlik limit, `GET /v1/kits` ile geçmiş. |

Anahtar üretme (sunucuda):

```bash
python -m app.apikeys create --name acme --rate 60
```

## 1. claude.ai / Claude Desktop: özel bağlayıcı (uzak MCP)

Ayarlar → Bağlayıcılar → **Özel bağlayıcı ekle**:

- Ad: `Satış Kiti`
- URL: `https://produck.tr/mcp`

Kimlik doğrulama istemez, demo modunda çalışır. (claude.ai özel bağlayıcıları yalnızca OAuth ya da kimliksiz bağlantı destekler; canlı mod için aşağıdaki Claude Code ya da yerel MCP yolunu kullanın.)

## 2. Claude Code

Uzak, canlı mod:

```bash
claude mcp add --transport http satis-kiti https://produck.tr/mcp --header "Authorization: Bearer sk_live_..."
```

Eklenti (MCP + `/kit` komutu + kullanım becerisi):

```bash
claude plugin marketplace add hasancagrigungor/saas-agent
claude plugin install satis-kiti@satis-kiti
```

Eklenti MCP sunucusunu `uvx --from productkit[mcp] product-mcp` ile başlatır ve şu ortam değişkenlerini okur: `PRODUCT_API_URL`, `PRODUCT_API_KEY` (boşsa demo).

Kullanım: `/satis-kiti:kit https://www.hepsiburada.com/...`

## 3. Claude Desktop: yerel MCP (stdio)

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "satis-kiti": {
      "command": "uvx",
      "args": ["--from", "productkit[mcp]", "product-mcp"],
      "env": { "PRODUCT_API_URL": "https://produck.tr", "PRODUCT_API_KEY": "sk_live_..." }
    }
  }
}
```

## MCP araçları

| Araç | Açıklama |
|---|---|
| `create_sales_kit(url, wait_seconds=120)` | Kiti başlatır, metin hazır olana kadar bekler, özet döner |
| `get_sales_kit(kit_id)` | Durum ve özet |
| `sample_sales_kit()` | Örnek kit (anahtarsız) |
| `list_sales_kits(limit=10)` | Anahtarınızla oluşturulan kitler |

İstem: `sales_kit(url)`.

## REST API

Belgeler: `https://produck.tr/docs`

```bash
curl -s https://produck.tr/v1/demo                                    # anahtarsız örnek
curl -s -X POST https://produck.tr/v1/kits -H "Authorization: Bearer sk_live_..." \
     -H "Content-Type: application/json" -d '{"url":"https://www.trendyol.com/...","media":true}'
curl -s https://produck.tr/v1/kits/<id>?since=0                       # durum + olaylar + sonuç
```

Durumlar: `running` → `text_ready` (metin hazır, medya sürüyor) → `done` | `failed`.

## productkit'i PyPI'a yayınlama

`product` adı PyPI'da başka bir projeye ait; dağıtım adı `productkit`, içe aktarma adı `product`.

```bash
cd packages/product
uv build
uvx twine upload dist/*        # PyPI API token'ı ister
```
