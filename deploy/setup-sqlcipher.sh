#!/usr/bin/env bash
# Build the SQLCipher Python driver against Homebrew sqlcipher so whole-DB
# encryption-at-rest can turn on. Idempotent. uv caches the built wheel, so
# later `uv sync --extra crypto` reuses it without rebuilding.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
command -v brew >/dev/null || { echo "Homebrew required." >&2; exit 1; }

brew list sqlcipher >/dev/null 2>&1 || { echo "› installing sqlcipher…"; brew install sqlcipher; }
PREFIX="$(brew --prefix sqlcipher)"
OSSL="$(brew --prefix openssl@4 2>/dev/null || brew --prefix openssl)"

echo "› building sqlcipher3 against $PREFIX …"
cd "$REPO/brain"
export CFLAGS="-I$PREFIX/include -I$OSSL/include"
export LDFLAGS="-L$PREFIX/lib -L$OSSL/lib"
export C_INCLUDE_PATH="$PREFIX/include:$OSSL/include"
export LIBRARY_PATH="$PREFIX/lib:$OSSL/lib"
uv sync --extra enrich --extra crypto

echo "› verifying FTS5 + sqlite-vec under SQLCipher…"
uv run python -c "
import sqlcipher3, sqlite_vec, tempfile, os
p=os.path.join(tempfile.mkdtemp(),'e.db'); c=sqlcipher3.connect(p)
c.execute('PRAGMA key=\"x'\"'\"'%s'\"'\"'\"' % ('ab'*32))
c.execute('CREATE VIRTUAL TABLE t USING fts5(x)')
c.enable_load_extension(True); sqlite_vec.load(c); c.enable_load_extension(False)
c.execute('CREATE VIRTUAL TABLE v USING vec0(embedding float[4])')
print('SQLCipher + FTS5 + sqlite-vec OK')
"
echo
echo "Ready. To encrypt the live DB:"
echo "  make uninstall-agents        # stop the brain (releases the DB)"
echo "  cd brain && uv run ambient secure --encrypt"
echo "  make install-agents          # restart, now reading encrypted"
