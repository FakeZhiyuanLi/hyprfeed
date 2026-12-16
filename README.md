# HyperFeed v2

A private, self-hosted morning briefing: free-text interests in, a verified
written briefing and a narrated episode out. Design: the "HyperFeed v2: PRD and
design" doc. v1 lives on branch archive/podcast-v1 of FakeZhiyuanLi/hyprfeed.

Status: milestone M0 (access, model gateway, probes, safe fetcher, measurements).

    ~/.local/bin/uv sync
    ~/.local/bin/uv run pytest          # offline tests
    ~/.local/bin/uv run pytest -m live  # probes against real servers
