from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    scrapedo_token: str = ""
    apify_tokens: str = ""  # virgülle ayrılmış
    wiro_api_key: str = ""
    wiro_api_secret: str = ""
    wiro_auth_mode: str = "auto"  # auto: secret varsa signature, yoksa key
    wiro_model: str = "google/gemini-3-8-flash"  # çıkarım, analiz, metin
    wiro_search_model: str = "google/gemini-3-8-flash"  # webSearch destekli
    wiro_analysis_model: str = "google/gemini-3-8-flash"  # içgörü ve satış metni
    wiro_competitor_model: str = "openai/gpt-5-5"  # rakip ürün keşfi (webSearch)
    fal_image_model: str = "fal-ai/nano-banana/edit"  # gerçek fotoğraftan sahne
    fal_video_model: str = "fal-ai/kling-video/v2.5-turbo/pro/image-to-video"  # 5 sn
    wiro_max_concurrency: int = 3  # Wiro: her $10 bakiye için 1 eşzamanlı görev ($50 -> 5)
    fal_key: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    fetch_chain: str = "scrapedo,playwright,apify"
    scrapedo_timeout: float = 60
    playwright_timeout: float = 45
    apify_timeout: float = 120
    apify_page_actor: str = "apify/rag-web-browser"

    rate_limit_per_hour: int = 10
    # true: anahtarsız API/MCP istekleri de gerçek kit üretir (IP limitiyle). false: örnek kit döner
    demo_live: bool = False
    # /connect ve /privacy sayfalarında görünen işletmeci ve iletişim (sunucuda .env ile)
    public_operator: str = "Produck"
    public_contact_email: str = ""

    @property
    def apify_token_list(self) -> list[str]:
        return [t.strip() for t in self.apify_tokens.split(",") if t.strip()]

    @property
    def fetch_chain_list(self) -> list[str]:
        return [p.strip() for p in self.fetch_chain.split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    """Anahtarlar önce data/keys.db'den (python -m app.keys set ...), yoksa ortam değişkeninden."""
    from . import keystore

    base = Settings()
    stored = {k: v for k, v in keystore.load().items() if v}
    return base.model_copy(update=stored)
