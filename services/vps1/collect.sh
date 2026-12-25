#!/bin/sh
# Collect the public site from HyperFeed on ms1 and switch to it. Runs as the
# site's own user from hyperfeed-site.timer. When ms1 does not answer, or
# nothing changed, the site stays as it is.
set -eu
site=${SITE:-$HOME/sites/news.betanine.dev}
from=${FROM:-http://ms1.tailde9d6d.ts.net:8195/public.tar.gz}
mkdir -p "$site/releases"
new=$(mktemp -d "$site/.new.XXXXXX")
trap 'rm -rf "$new"' EXIT
# With the etag of the last copy, ms1 sends nothing (304) when that is still the site.
[ -e "$site/etag" ] || : > "$site/etag"
got=$(curl -fsS --max-time 600 --max-filesize 200000000 -w '%{http_code}' \
    --etag-compare "$site/etag" --etag-save "$new/etag" -o "$new/site.tar.gz" "$from")
if [ "$got" = 304 ]; then exit 0; fi
mkdir "$new/site"
# Dated now (-m): the copy itself is dated 1970, and browsers would keep such a page for years.
tar -xmzf "$new/site.tar.gz" -C "$new/site" --no-same-owner
test -s "$new/site/index.html"
test -s "$new/site/style.css"
release=releases/$(date -u +%Y%m%dT%H%M%SZ)
mv "$new/site" "$site/$release"
ln -s "$release" "$new/current"
mv -T "$new/current" "$site/current"
mv "$new/etag" "$site/etag"
# A story taken down should not linger: keep only the release before this one.
ls -1d "$site"/releases/* | sort | head -n -2 | xargs -r rm -rf
echo "now $release"
