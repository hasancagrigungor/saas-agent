import os
import tempfile

# Testler gerçek data/keys.db ve data/kits.db'yi asla kullanmasın (gerçek API'lere istek atılmasın)
_tmp = tempfile.mkdtemp()
os.environ["KEYSTORE_PATH"] = os.path.join(_tmp, "keys.db")
os.environ["KITS_DB_PATH"] = os.path.join(_tmp, "kits.db")
os.environ["API_KEYS_DB_PATH"] = os.path.join(_tmp, "apikeys.db")
