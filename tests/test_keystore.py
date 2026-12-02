import io

import pytest

from app import keystore
from app.config import Settings
from app.keys import main as cli


def test_set_load_and_overwrite(tmp_path):
    db = tmp_path / "k.db"
    keystore.set_key("wiro_api_key", " abc12345 \n", db=db)
    keystore.set_key("WIRO_API_KEY", "newkey9999", db=db)
    assert keystore.load(db) == {"wiro_api_key": "newkey9999"}


def test_apify_tokens_are_multi_value(tmp_path):
    db = tmp_path / "k.db"
    keystore.set_key("APIFY_TOKENS", "apify_api_aaaa1111", "hasan", db=db)
    keystore.set_key("APIFY_TOKENS", "apify_api_bbbb2222", "seyma", db=db)
    keystore.set_key("APIFY_TOKENS", "apify_api_bbbb2222", "seyma", db=db)  # tekrar eklenmez
    assert keystore.load(db)["apify_tokens"] == "apify_api_aaaa1111,apify_api_bbbb2222"
    s = Settings(_env_file=None).model_copy(update=keystore.load(db))
    assert s.apify_token_list == ["apify_api_aaaa1111", "apify_api_bbbb2222"]
    assert keystore.remove_key("APIFY_TOKENS", "2222", db=db) == 1
    assert keystore.load(db)["apify_tokens"] == "apify_api_aaaa1111"


def test_masked_never_reveals_value(tmp_path):
    db = tmp_path / "k.db"
    keystore.set_key("FAL_KEY", "supersecretvalue1234", db=db)
    rows = keystore.masked(db)
    assert rows[0]["value"] == "…1234" and "supersecret" not in str(rows)


def test_rejects_unknown_and_empty(tmp_path):
    with pytest.raises(ValueError):
        keystore.set_key("OPENAI_KEY", "x", db=tmp_path / "k.db")
    with pytest.raises(ValueError):
        keystore.set_key("FAL_KEY", "  ", db=tmp_path / "k.db")


def test_missing_db_loads_empty(tmp_path):
    assert keystore.load(tmp_path / "none.db") == {}


def test_cli_set_via_stdin_and_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(keystore, "DEFAULT_DB", tmp_path / "k.db")
    monkeypatch.setattr("sys.stdin", io.StringIO("scrapedo_token_value_9876\n"))
    assert cli(["set", "SCRAPEDO_TOKEN", "--stdin"]) == 0
    assert cli(["list"]) == 0
    out = capsys.readouterr().out
    assert "…9876" in out and "scrapedo_token_value" not in out
    assert "WIRO_API_KEY" in out and "(yok)" in out


def test_rejects_value_already_used_by_another_key(tmp_path):
    db = tmp_path / "k.db"
    keystore.set_key("WIRO_API_KEY", "samevalue1234", db=db)
    with pytest.raises(ValueError, match="WIRO_API_KEY"):
        keystore.set_key("SCRAPEDO_TOKEN", "samevalue1234", db=db)
