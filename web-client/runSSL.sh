#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

cert_dir=../dev-assets/certs
if [[ -f certs.local/local-cert.pem && -f certs.local/local-key.pem ]]; then
    cert_dir=certs.local
fi
export DEV_SSL_CERT="${DEV_SSL_CERT:-$cert_dir/local-cert.pem}"
export DEV_SSL_KEY="${DEV_SSL_KEY:-$cert_dir/local-key.pem}"
export DEV_API_PROXY_TARGET="${DEV_API_PROXY_TARGET:-http://127.0.0.1:8080}"
export VITE_API_BASE_URL=""
export VITE_HOMEBASE_USE_SAME_ORIGIN=1

if [[ "${1:-}" == "--legacy" ]]; then
    shift
    npm run dev:legacy -- --host "$@"
elif [[ "${1:-}" == "--offline" ]]; then
    shift
    npm run build
    npm run preview -- --host "$@"
else
    npm run dev -- --host "$@"
fi

