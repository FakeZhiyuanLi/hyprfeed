#!/bin/sh
# Publish https://news.betanine.dev on this server. Run once with sudo:
#   sudo sh /home/betanine/sites/news.betanine.dev/setup/setup.sh
# It installs an nginx site, gets a Let's Encrypt certificate for this one
# name (webroot method, like the other betanine.dev sites), then switches the
# site to HTTPS. It changes nothing else.
set -eu
SITE=/home/betanine/sites/news.betanine.dev
CONF=/etc/nginx/sites-available/news.betanine.dev

[ "$(id -u)" -eq 0 ] || { echo "Run this with sudo." >&2; exit 1; }
[ -d "$SITE/current" ] || { echo "Missing $SITE/current" >&2; exit 1; }

echo "1/3 HTTP site for the certificate check"
install -m 644 "$SITE/setup/news.betanine.dev.http.conf" "$CONF"
ln -sfn "$CONF" /etc/nginx/sites-enabled/news.betanine.dev
nginx -t
systemctl reload nginx

echo "2/3 Certificate for news.betanine.dev"
certbot certonly --webroot -w "$SITE/acme" -d news.betanine.dev --non-interactive --keep-until-expiring

echo "3/3 HTTPS site"
install -m 644 "$SITE/setup/news.betanine.dev.conf" "$CONF"
nginx -t
systemctl reload nginx
echo "Done: https://news.betanine.dev/"
