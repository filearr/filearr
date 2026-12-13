#!/bin/bash
# Focus 1: response-header matrix. GET (curl -D -) because FastAPI API routes
# do not answer HEAD (a HEAD on /api/v1/version falls through to the SPA mount
# and 404s).
# usage: f1-headers.sh <static dir> <base> [extra curl opts…]
#   direct:          f1-headers.sh app/static http://127.0.0.1:8484
#   Caddy internal:  f1-headers.sh app/static https://127.0.0.1:8443 -k --noproxy '*'
#   Caddy acme-test: f1-headers.sh app/static https://filearr.filearr.test:9443 -k --noproxy '*' --resolve filearr.filearr.test:9443:127.0.0.1
S=$1; B=$2; shift 2
JS=$(cd "$S" && ls assets/*.js | head -1); WB=$(cd "$S" && ls workbox-*.js)
for p in / /index.html /$JS /$WB /sw.js /theme-boot.js /manifest.webmanifest /icon-512.png /swagger-ui/swagger-ui.css /api/v1/version /api/docs /docs/ /search; do
  echo "=== GET $p"; curl -s -o /dev/null -D - "$@" "$B$p" | tr -d '\r' | grep -v -i '^date:'
done
