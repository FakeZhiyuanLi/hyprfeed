# MinIO on Hetzner → iPhone podcast app

Storage for HyperFeed episodes: the laptop writes an MP3 and a transcript per
run, this puts them somewhere an iPhone podcast app can fetch them.

    domain    tetrisatuci.org
    S3 API    127.0.0.1:9003  ->  https://s3.tetrisatuci.org
    console   127.0.0.1:9004  ->  https://console.tetrisatuci.org (optional)


Assumes Ubuntu/Debian. Treat versions and paths as common defaults, not facts
about your box.

## 1. DNS first
The certificate step depends on this resolving.
    s3.tetrisatuci.org       A -> your Hetzner IP
    console.tetrisatuci.org  A -> same IP   (optional; skip if you only use mc)

## 2. Install MinIO
    ssh you@YOUR_SERVER_IP
    wget https://dl.min.io/server/minio/release/linux-amd64/minio -O /tmp/minio
    sudo install -m 755 /tmp/minio /usr/local/bin/minio
    sudo useradd -r -s /sbin/nologin minio-user
    sudo mkdir -p /var/lib/minio
    sudo chown minio-user:minio-user /var/lib/minio

## 3. Credentials and service
Generate the password with `openssl rand -base64 32`. MinIO rejects trivial
ones, and this is the root credential for everything you store.

    sudo tee /etc/default/minio >/dev/null <<'EOF'
    MINIO_VOLUMES="/var/lib/minio"
    MINIO_OPTS="--address :9003 --console-address :9004"
    MINIO_ROOT_USER=hyperfeed-admin
    MINIO_ROOT_PASSWORD=REPLACE_ME
    EOF
    sudo chmod 600 /etc/default/minio

    sudo tee /etc/systemd/system/minio.service >/dev/null <<'EOF'
    [Unit]
    Description=MinIO
    After=network-online.target
    Wants=network-online.target

    [Service]
    User=minio-user
    Group=minio-user
    EnvironmentFile=/etc/default/minio
    ExecStart=/usr/local/bin/minio server $MINIO_OPTS $MINIO_VOLUMES
    Restart=always
    LimitNOFILE=65536

    [Install]
    WantedBy=multi-user.target
    EOF

    sudo systemctl daemon-reload
    sudo systemctl enable --now minio
    sudo systemctl status minio

## 4. TLS via nginx
NOT OPTIONAL: iOS App Transport Security blocks plain HTTP media, so a podcast
app will fail to download over http://.

    sudo apt update && sudo apt install -y nginx certbot python3-certbot-nginx

/etc/nginx/sites-available/minio:

    server {
        listen 80;
        server_name s3.tetrisatuci.org;

        # A 15-minute episode is 15 MB+; nginx's 1 MB default rejects the upload.
        client_max_body_size 200M;

        location / {
            proxy_pass http://127.0.0.1:9003;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_connect_timeout 300;
            chunked_transfer_encoding off;
        }
    }

Optional — the web console, /etc/nginx/sites-available/minio-console:

    server {
        listen 80;
        server_name console.tetrisatuci.org;

        location / {
            proxy_pass http://127.0.0.1:9004;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $scheme;
            # the console uses websockets
            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection "upgrade";
        }
    }

    sudo ln -s /etc/nginx/sites-available/minio /etc/nginx/sites-enabled/
    sudo ln -s /etc/nginx/sites-available/minio-console /etc/nginx/sites-enabled/
    sudo nginx -t && sudo systemctl reload nginx
    sudo certbot --nginx -d s3.tetrisatuci.org -d console.tetrisatuci.org

The console is the root credential's front door. If you are not using it, skip
this block and leave 9004 unreachable — one less thing exposed.

## 5. Firewall
Leave 9003 and 9004 CLOSED to the internet — nginx reaches them over
localhost. Mirror this in the Hetzner Cloud firewall if you use one.

    sudo ufw allow 22,80,443/tcp
    sudo ufw enable

## 6. Bucket and a non-root key
    wget https://dl.min.io/client/mc/release/linux-amd64/mc -O /tmp/mc
    sudo install -m 755 /tmp/mc /usr/local/bin/mc

    mc alias set hf https://s3.tetrisatuci.org hyperfeed-admin YOUR_ROOT_PASSWORD
    mc mb hf/hyperfeed
    mc anonymous set download hf/hyperfeed

`anonymous set download` = publicly readable, not writable. A podcast client
fetches the MP3 with no credentials. A private bucket would force presigned
URLs, which EXPIRE — and an expiring URL inside an RSS enclosure breaks the
feed a day later.

A writer key, so the laptop never holds the root credential:

    mc admin user add hf hyperfeed-uploader ANOTHER_GENERATED_SECRET
    mc admin policy attach hf readwrite --user hyperfeed-uploader

## 7. Laptop side
Add to .env — WITHOUT inline comments. The parser strips " #" now, but a
trailing comment on an id previously produced a padded value that failed
inside a URL path.

    S3_ENDPOINT=https://s3.tetrisatuci.org
    S3_BUCKET=hyperfeed
    S3_ACCESS_KEY=hyperfeed-uploader
    S3_SECRET_KEY=ANOTHER_GENERATED_SECRET
    PODCAST_AUDIO_BASE_URL=https://s3.tetrisatuci.org/hyperfeed
    PODCAST_FEED_BASE_URL=https://s3.tetrisatuci.org/hyperfeed

PODCAST_AUDIO_BASE_URL is the one that does the work: publish/feed.py builds
every enclosure as {PODCAST_AUDIO_BASE_URL}/{niche}/{run_id}.mp3, and the
Prefect episode-audio artifact link resolves through the same helper. Set it
and both point at the VPS with no code change.

    mc alias set hfup https://s3.tetrisatuci.org hyperfeed-uploader ANOTHER_GENERATED_SECRET
    mc cp runs/run39/narration.mp3 hfup/hyperfeed/tech/run39.mp3
    mc cp runs/run39/segment.json  hfup/hyperfeed/tech/run39.json

{niche}/{run_id}.mp3 is exactly what publish/serve.py's resolve() parses
locally, so hosted and local copies stay interchangeable.

## 8. Publish the feed and subscribe
    .venv/bin/python run.py --feed tech > /tmp/tech.xml
    mc cp /tmp/tech.xml hfup/hyperfeed/tech.xml

FEED_BASE_URL is a DIRECTORY, not the file: feed.py builds its own self-link
as {PODCAST_FEED_BASE_URL}/{niche}.xml. Point it at .../hyperfeed and upload
to hyperfeed/tech.xml, or the feed advertises a URL it does not live at.

Verify BEFORE touching the phone:

    curl -sI https://s3.tetrisatuci.org/hyperfeed/tech/run39.mp3 | head -3
    curl -s  https://s3.tetrisatuci.org/hyperfeed/tech.xml | head -20

Want 200, Content-Type: audio/mpeg, and a Content-Length matching the local
file. Then subscribe to
    https://s3.tetrisatuci.org/hyperfeed/tech.xml
in Overcast, Pocket Casts or Apple Podcasts.

## Four things worth knowing

1. THE UPLOAD STEP DOES NOT EXIST IN THE CODE. feed.py builds the URLs and
   serve.py serves locally, but nothing copies to a remote. The `mc cp` calls
   above are manual. Wiring it in belongs in publish/, taking bytes from
   storage/runs.py — only that module may touch the filesystem, and serve.py
   already sets the precedent with read_file_bytes().

2. FEED CORRECTNESS DEPENDS ON NARRATION METADATA. enclosure length comes
   from narration.audio_bytes and itunes:duration from duration_seconds.
   Episodes produced before that metadata existed will be undated or unsized.

3. CONTENT-TYPE MATTERS MORE THAN USUAL. MinIO infers it from the extension,
   so .mp3 serves as audio/mpeg — upload without the extension and some
   clients silently refuse to play. The curl -I check catches it.

4. SINGLE VPS, SINGLE COPY. No replication, and the backing disk is whatever
   Hetzner gave you. Snapshot the volume or sync the bucket elsewhere before
   this is the only copy of your episodes.

## Transcripts
They upload fine as JSON, but podcast apps will not display them until the
feed emits a <podcast:transcript> tag. feed.py currently registers only the
itunes, atom and content namespaces.
