#!/usr/bin/env bash
# One-time: create a stable self-signed code-signing identity so TCC permission
# grants (Screen Recording / Accessibility / Input Monitoring) persist across
# rebuilds. Idempotent. Free — no Apple Developer account needed.
set -euo pipefail

CERT_CN="Ambient Local Signing"
KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"

if security find-identity -v -p codesigning 2>/dev/null | grep -q "$CERT_CN"; then
  echo "› signing identity '$CERT_CN' already present"
  exit 0
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

cat > "$TMP/cs.cnf" <<EOF
[req]
distinguished_name = dn
x509_extensions = v3
prompt = no
[dn]
CN = $CERT_CN
[v3]
basicConstraints = critical, CA:false
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
EOF

echo "› generating self-signed code-signing certificate…"
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" -days 3650 \
  -config "$TMP/cs.cnf" >/dev/null 2>&1
openssl pkcs12 -export -inkey "$TMP/key.pem" -in "$TMP/cert.pem" \
  -out "$TMP/id.p12" -name "$CERT_CN" -passout pass:ambient >/dev/null 2>&1

echo "› importing into the login keychain (granting codesign access)…"
security import "$TMP/id.p12" -k "$KEYCHAIN" -P ambient -T /usr/bin/codesign >/dev/null

echo
echo "Created '$CERT_CN'. If codesign later asks to use the key, click \"Always Allow\"."
security find-identity -v -p codesigning | grep "$CERT_CN" || \
  echo "(note: not listed as -v valid, but codesign can still sign by name)"
