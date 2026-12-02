import os
import tempfile

# Testler gerçek data/keys.db'yi asla okumasın (gerçek API'lere istek atılmasın)
os.environ["KEYSTORE_PATH"] = os.path.join(tempfile.mkdtemp(), "keys.db")
