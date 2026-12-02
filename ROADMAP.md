# Satış Kiti Ajanı · Roadmap (Buildathon '26)

> Kullanıcı: **Pazaryerinde satış yapan KOBİ.** Ürün linkini yapıştırır, 2-3 dakikada rakip fiyatları, müşteri şikâyetlerini, trendi ve satışa hazır listing içeriğini alır.
> Kod donma: **16:30** · Demo: 3 dk, rastgele 15 üründen biri.

---

## 1. Mimari

```
Ürün linki
   │
   ▼
Wiro Agent (orkestra) ── kaynak seçimi, çıkarım, analiz, metin
   │
   ├── Fetch katmanı (sırayla dener)
   │     1. Scrape.do  (render=true, super=true, geoCode=tr)   ← zorunlu sponsor, ana yol
   │     2. Playwright (headless Chromium, stealth)            ← Scrape.do hata/boş dönerse
   │     3. Apify actor (sitenin hazır scraper'ı varsa)        ← son çare
   │
   ├── Sinyal katmanı (Apify, paralel)
   │     Instagram · Google Trends · Google Shopping · Şikayetvar · TikTok/YouTube
   │
   ├── fal ── kullanım sahnesi görseli + 5-8 sn video (async, demo başında tetiklenir)
   │
   ▼
Satış Kiti: dashboard (public URL) + PDF
```

**Stack:** Python 3.12 · FastAPI · httpx (async) · Playwright · apify-client · Jinja2 + HTMX (dashboard) · WeasyPrint (PDF) · SQLite (sadece job durumu, kişisel veri yok) · Render/Railway/Fly deploy.

---

## 2. Fetch katmanı: Scrape.do → Playwright → Apify

Tek arayüz: `fetch(url, need=["price","stock","reviews"]) -> FetchResult`

| Sıra | Sağlayıcı | Ne zaman geçilir | Not |
|---|---|---|---|
| 1 | **Scrape.do** | Her istekte ilk deneme | `render=true`, `super=true` (residential), `geoCode=tr`, timeout 45 sn |
| 2 | **Playwright** | Scrape.do 4xx/5xx, timeout, captcha sayfası, ya da LLM çıkarımı boş fiyat döndürürse | Stealth ayarları, TR locale/timezone, gerçek UA, `networkidle` bekle, yorum sekmesine scroll |
| 3 | **Apify** | İkisi de başarısızsa ve site için hazır actor varsa (Amazon, Trendyol, Hepsiburada) | Key havuzundan (bkz. §3) |

- **Başarı kontrolü:** HTML geldi diye başarılı sayma. Wiro LLM çıkarımından sonra `price != null` değilse sonraki sağlayıcıya geç.
- **Kaynak izi:** Her sonuçta `source_url`, `fetched_at` ve `via` (scrapedo/playwright/apify) tutulur. Dashboard'da gösterilir.
- ⚠️ **Kural:** Case "Scrape.do en az 2 kaynaktan veri çeksin" diyor. Playwright/Apify **yedek**tir. Demo akışında Scrape.do'nun en az 2 kaynakta gerçekten kullanıldığı logda/ekranda görünmeli.
- Playwright yerelde kolay, deploy'da ağırdır. Docker imajı `mcr.microsoft.com/playwright/python` ile kurulur. Sadece fallback olduğu için tek worker yeter.

---

## 3. Apify key havuzu (çoklu hesap, otomatik geçiş)

```
APIFY_TOKENS=apify_api_xxx,apify_api_yyy,apify_api_zzz   # .env, sadece sunucu
```

`ApifyPool` davranışı:
1. Açılışta her token için `GET /v2/users/me/limits` çağırır, kalan krediyi (`monthlyUsageUsd` / limit) okur, en çok kalanı başa alır.
2. Actor çağrısı **402 / 403 / "usage limit exceeded" / "not enough credits"** dönerse token'ı `exhausted` işaretler, aynı isteği sıradaki token'la tekrar dener.
3. 429 (rate limit) → aynı token'da exponential backoff, 2. denemede sonraki token.
4. Tüm token'lar biterse sinyal bölümü "Kaynak şu an alınamadı" olarak işaretlenir. Kit yine üretilir, ajan çökmez.
5. `/admin/health` endpoint'i token başına kalan krediyi gösterir (token'ın kendisini değil, son 4 hanesini).

> ⚠️ Apify şartları, ücretsiz katmanı aşmak için **aynı kişinin birden fazla hesap açmasını** yasaklıyor. Havuz, **takım üyelerinin her birinin kendi hesabı** ya da ücretli hesap için meşru bir failover olarak kullanılmalı.

---

## 4. Apify sinyal kaynakları

Actor ID'leri Apify Store'dan doğrulanmalı (isimler değişebiliyor). Hepsi `max_items` limitli ve 60 sn timeout'lu çalışır.

| Öncelik | Kaynak | Actor (doğrula) | Satış Kiti'ne katkısı |
|---|---|---|---|
| P0 | **Google Trends** | `apify/google-trends-scraper` | TR'de son 12 ay ilgi eğrisi, sezonsallık, ilgili sorgular. "Ne zaman kampanya yapmalı" |
| P0 | **Instagram** | `apify/instagram-hashtag-scraper`, `apify/instagram-scraper` | Ürün/marka hashtag'i: gönderi hacmi, kullanım bağlamı, caption'lardaki övgü/şikâyet. Görsel sahne fikri |
| P0 | **Google Shopping / Arama** | `apify/google-search-scraper` | Aynı ürünü satan diğer siteleri bulmak, eşleştirme. Pazar kartının ana besleyicisi |
| P1 | **Şikayetvar** | Scrape.do + LLM (hazır actor yoksa) | TR'ye özgü "neden vazgeçiyor": kargo, garanti, sahte ürün şikâyetleri |
| P1 | **Akakçe / Cimri** | Scrape.do + LLM | Tek sayfada 10+ satıcının fiyatı. Fiyat aralığı için en hızlı kaynak |
| P1 | **TikTok** | `clockworks/tiktok-scraper` | Viral mi? Video hacmi, video senaryosu için hook fikri |
| P2 | **YouTube** | `streamers/youtube-scraper` | İnceleme videosu başlıkları, en çok izlenen itirazlar |
| P2 | **Amazon reviews** | `junglee/amazon-reviews-scraper` | Amazon linki gelirse yorum derinliği |
| P2 | **Ekşi Sözlük** | Scrape.do + LLM | Uzun vadeli kullanım şikâyetleri |

**KVKK:** Hiçbir kaynaktan kullanıcı adı, profil linki, profil fotoğrafı saklanmaz. Actor çıktısı bellekte sadece `text`, `rating`, `date`, `likes` alanlarına indirgenir.

---

## 5. Wiro'nun rolü (zorunlu, göstermelik olmamalı)

1. **Ürün kimliği çıkarımı:** linkten marka, model, varyant, GTIN/EAN → arama sorguları üretir.
2. **Kaynak seçimi:** hangi sitelere ve hangi Apify actor'lerine gidileceğine karar verir (ör. kitap için Instagram düşük öncelik, kozmetik için yüksek).
3. **Yapılandırılmış çıkarım:** sadeleştirilmiş HTML'den JSON şemasına `{price, currency, in_stock, seller, rating, reviews[]}`.
4. **Ürün eşleştirme:** "aynı ürün mü?" kontrolü (model kodu ve varyant). Yanlış eşleşmeleri eler.
5. **Analiz:** top 3 övgü, top 3 şikâyet, top sorular, her biri kaynak linkiyle.
6. **Metin:** başlık, kısa açıklama, SSS cevabı, fal için görsel/video prompt'u (ürün özelliğini değiştirmeyecek şekilde).

---

## 6. fal

- Görsel: ürünün **gerçek fotoğrafı** + Wiro'nun sahne prompt'u → image-to-image / edit modeli. Ürün şekli ve rengi korunur.
- Video: üretilen sahneden image-to-video, 5-8 sn. Linke tıklandığı an **async** başlar, dashboard'da progress gösterilir.
- Opsiyonel: fal TTS ile 1 cümlelik seslendirme.
- PDF'te video için kapak karesi + link.

---

## 7. Zaman planı

| Saat | İş | Çıktı |
|---|---|---|
| ~09:30–10:30 | Repo, FastAPI iskeleti, `.env`, deploy pipeline (boş sayfa canlıda) | Public URL çalışıyor |
| 10:30–12:00 | Fetch katmanı: Scrape.do + Playwright fallback, Wiro çıkarım şeması. 15 linkle test | 15/15 ürün için fiyat+stok |
| 12:00–13:00 | Apify havuzu + Google Trends + Google Search (eşleştirme) | Pazar kartı dolu |
| 13:00–14:00 | Müşteri sesi: yorumlar + Instagram + Şikayetvar → Wiro analiz | Övgü/şikâyet/SSS + kaynak izi |
| 14:00–15:00 | fal görsel+video (async), metin üretimi, dashboard UI | Uçtan uca kit |
| 15:00–15:30 | PDF, rate limit (IP başına 5 istek/saat), hata mesajları | Satış Kiti tamam |
| 15:30–16:15 | **Özellik yok.** 15 linkin hepsiyle test, demo provası, çıktıları kaydet | Scrape.do örnekleri, PDF'ler, medya |
| 16:15–16:30 | Drive teslim: BILGI.txt, repo zip, veriler, medya | ✅ |

**Kesme sırası (zaman yetmezse):** P2 kaynaklar → TikTok → seslendirme → Playwright deploy (yerelde kalsın). **Kesilmez:** Scrape.do 2+ kaynak, Wiro analiz, fal görsel+video, PDF.

---

## 8. Demo (3 dk)

1. **0:00** Rastgele ürün linkini yapıştır, *Başlat*. Video üretimi hemen başlar.
2. **0:15** Canlı log akışı: "Scrape.do → Trendyol ✓, Hepsiburada ✓, Akakçe ✓ · Apify → Trends ✓, Instagram ✓".
3. **0:45** Pazar kartı: fiyat aralığı çubuğunda ürünün yeri.
4. **1:20** Müşteri sesi: 3 övgü, 3 şikâyet, kaynak linkleri.
5. **1:50** Yeni listing metni, eski metinle yan yana.
6. **2:20** Görsel + video hazır, PDF indir.
7. **2:45** Tek cümle: "KOBİ bunu ayda X TL'ye alır, çünkü bir ajans aynı işi Y TL'ye ve 3 günde yapıyor."

---

## 9. Riskler

| Risk | Önlem |
|---|---|
| Trendyol/Hepsiburada/Amazon bot koruması | Scrape.do `super=true` → Playwright → Apify actor |
| Yanlış ürün eşleşmesi (farklı varyant) | Wiro model kodu kontrolü, emin değilse "olası eşleşme" etiketi |
| Video sahnede yetişmiyor | İlk saniyede başlat, progress bar. Önce görsel gösterilir |
| Apify kredisi bitiyor | Token havuzu + sinyalsiz çalışabilen kit |
| Salondaki herkes linki deniyor | IP rate limit + aynı URL için kısa cache (public kullanıcılar için). Demo isteğinde cache kapalı (`?fresh=1`), çünkü önceden kaydedilmiş veri kabul edilmiyor |
| Kural ihlali (KVKK, sahte özellik) | Kişisel alanlar actor çıktısında atılır. fal prompt'unda "ürünü değiştirme" kısıtı |
