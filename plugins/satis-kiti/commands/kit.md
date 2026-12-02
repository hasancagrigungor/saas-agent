---
description: Ürün linkinden Satış Kiti çıkar (rakip fiyatı, müşteri sesi, listing metni)
argument-hint: <ürün linki>
---

Şu ürün için Satış Kiti hazırla: $ARGUMENTS

1. `create_sales_kit` aracını `url` = yukarıdaki link ile çağır.
2. Sonuç `next_step` içeriyorsa birkaç saniye sonra `get_sales_kit` ile tekrar dene (en çok 5 kez).
3. `demo_notice` varsa kullanıcıya bunun örnek kit olduğunu ve kendi ürünü için `PRODUCT_API_KEY` gerektiğini ilk satırda söyle.
4. Kısa ve Türkçe raporla:
   - **Fiyat konumu:** bu ürünün fiyatı, pazardaki en düşük/en yüksek, fiyat önerisi
   - **Rakipler:** en fazla 3, her biri tek satır
   - **Müşteri sesi:** en sık 3 şikâyet ve listing'de nasıl karşılanacağı, en güçlü 2 övgü
   - **Listing:** önerilen başlık ve kısa açıklama
   - **Linkler:** `kit_url` ve `pdf_url`
