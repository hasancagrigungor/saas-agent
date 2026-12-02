---
name: satis-kiti
description: Kullanıcı bir pazaryeri ürün linki (Hepsiburada, Trendyol, Amazon TR, n11 …) paylaşıp rakip fiyatı, fiyat konumu, müşteri yorumları/şikâyetleri, ürün açıklaması/listing metni ya da ürün görseli/videosu istediğinde satis-kiti MCP araçlarıyla Satış Kiti çıkarmak için kullan.
---

# Satış Kiti

Satış Kiti, KOBİ satıcıları için tek bir ürün linkinden şunları üretir: pazar kartı (satıcılar ve fiyatlar), rakip ürünler, müşteri sesi analizi (övgü, şikâyet, satın alma öncesi sorular), satışa hazır listing metni, kullanım sahnesi görseli ve 5 sn video.

## Araçlar (satis-kiti MCP sunucusu)

| Araç | Ne zaman |
|---|---|
| `create_sales_kit(url, wait_seconds=120)` | Kullanıcı ürün linki verdiğinde. Metin kiti 1-3 dk sürer. |
| `get_sales_kit(kit_id)` | Önceki çağrı `next_step` döndürdüyse ya da kullanıcı eski bir kiti sorarsa. |
| `sample_sales_kit()` | Kullanıcı "ne yapıyor, örnek göster" derse. Anahtar gerektirmez. |
| `list_sales_kits(limit)` | Kullanıcı önceki kitlerini sorarsa (sadece canlı modda dolu). |

## Kurallar

- **Demo modu:** `PRODUCT_API_KEY` yoksa araçlar örnek (Stanley termos) kiti döndürür ve `demo_notice` alanı bulunur. Bunu asla kullanıcının ürünüymüş gibi sunma; açıkça "örnek kit" de.
- Fiyatları `2.649 TL` biçiminde yaz. Kaynaklarda olmayan fiyat ya da yorum uydurma; yalnızca araç çıktısını kullan.
- Listing metnini önerirken şikâyetleri karşılayan cümleleri öne çıkar (ör. kargoda ezilme şikâyeti → "darbeye dayanıklı kutuda gönderilir").
- Raporun sonuna `kit_url` (paylaşılabilir dashboard) ve `pdf_url` linklerini ekle.

## Kurulum notu

Canlı mod için ortam değişkenleri: `PRODUCT_API_URL` (Satış Kiti sunucusu) ve `PRODUCT_API_KEY` (`sk_live_...`). Anahtar, sunucu sahibi tarafından `python -m app.apikeys create --name <isim>` ile üretilir.
