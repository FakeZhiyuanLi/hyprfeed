# HyperFeed

What I was interested in, and what was in the news about it. It is made for one
person and shown at [news.betanine.dev](https://news.betanine.dev/).

I write down what I follow, in plain words. Every night a model at home reads
the news for me, writes a short briefing, and checks every line against its
article. Each day stays on the site with the topics it was made for.

    gather   the feeds of sources.py: what is new since yesterday
    sift, group, rank   (stages/rank.py) what is on topic, which reports are one
             event, what each event is worth
    report   one article per event, read whole
    extract, write, verify   checked facts, a story, every line checked against
             the article
    illustrate   the articles' own pictures, once the briefing is out

`hyperfeed/nightly.py` runs them and keeps every result in SQLite, so a night
that stopped goes on from there. `hyperfeed/app/` is the private page to read it
on, choose interests and mark a line wrong. Why it works the way it does:
[docs/decisions.md](docs/decisions.md).

    ~/.local/bin/uv sync
    ~/.local/bin/uv run pytest
    .venv/bin/python -m hyperfeed.app.manage migrate
    .venv/bin/python -m hyperfeed.nightly [YYYY-MM-DD]
    .venv/bin/python -m hyperfeed.app.serve     # http://127.0.0.1:8195/

In service on ms1 (services/ms1/): `deploy.sh` puts main in its own checkout and
starts two LaunchAgents, the reader and the night (02:00, again at 04:00 and
05:30 if it did not finish). Logs are in ~/.local/state/hyperfeed.

The public site: `hyperfeed/app/public.py` renders the days as plain files, and
the reader serves them as `/public.tar.gz` (`/public/` is the preview). vps1
collects that every 15 minutes (services/vps1/), needs no key to ms1, and keeps
the last copy when ms1 is down. A story goes out by itself, but only if its
interest is ticked public, and it comes down when a line of it is marked wrong.
The article's own sentences never leave. Its lead picture does
(fetch/picture.py): credited, linked, and gone after 30 days or with its story.
The pages ask search engines to stay away (`noindex` in public/base.html).
Setup, once: `sudo sh ~/sites/news.betanine.dev/setup/setup.sh` on vps1.

The first version, which made videos and podcasts, is on the branch
`archive/podcast-v1`.
