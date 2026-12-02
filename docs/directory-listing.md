# Connector directory listing (Anthropic, OpenAI)

Fields for claude.ai/directory/manage → Submit new → MCP connector. Reused for the ChatGPT plugin submission.

| Field | Value |
|---|---|
| Server URL | `https://produck.tr/mcp` |
| Server name (≤100) | Produck – Sales Kit for Marketplace Sellers |
| One-liner (≤200) | Turn a Hepsiburada, Trendyol or Amazon TR product link into a sales kit: competitor prices, customer complaints and praise, and ready listing copy. |
| Categories | Sales, Productivity (and Marketing if offered) |
| Documentation URL | https://produck.tr/connect |
| Privacy policy URL | https://produck.tr/privacy |
| Support contact | (the operator's e-mail, as set in PUBLIC_CONTACT_EMAIL) |
| Icon | `app/static/logo-square.png` |
| Slug (permanent) | `produck` |
| Authentication | None (public data) |
| Data handling | Own API (Produck); fetches public web pages via Scrape.do/Apify; no health data, no sponsored content |
| Reads / writes | Both: `create_sales_kit` creates a kit on Produck; the other three tools are read-only |

## Description (≤2000)

Produck helps small sellers on Turkish marketplaces prepare a product for sale. Give Claude a product page link from Hepsiburada, Trendyol, Amazon TR, n11 or a similar store, and Produck builds a sales kit in Turkish:

- Sellers and prices for the same product, and where this listing's price sits in the market
- Comparable competitor products with their advantages and disadvantages
- Customer praise and complaints summarized from public reviews and complaint sites, with short quotes
- Questions buyers ask before purchasing, with answers found in the sources
- Listing copy: a suggested product title and description that addresses the common complaints

A kit takes one to three minutes. Each kit also has a shareable web page and a PDF on produck.tr.

No account is needed. Use is free within an hourly limit. The connector returns text only.

## Use cases

1. A seller pastes their product link and asks how their price compares with other sellers and similar products.
2. A seller asks what buyers complain about for this product and how to address it in the listing.
3. A seller asks for a new title and description for their listing based on real customer feedback.

Prerequisites: none (no account or plan). Works on public product pages from Turkish marketplaces.

## Example prompts

- "Bu termosun rakip fiyatlarını ve müşteri şikâyetlerini çıkar: https://www.hepsiburada.com/…"
- "Bu ürün için şikâyetleri karşılayan bir başlık ve açıklama yaz: https://www.trendyol.com/…"
- "Bana örnek bir satış kiti göster."
