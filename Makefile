# HyperFeed — every command you need, in one place.
#
# `make` on its own lists what is here. Everything runs inside .venv, so no
# target needs the virtualenv activated first.

VENV  := .venv
PY    := $(VENV)/bin/python
PIP   := $(VENV)/bin/pip
PORT  ?= 8321
NICHE ?= tech

# A full run takes minutes and a sleeping laptop kills it mid-flight. Empty
# on anything that is not macOS, where it is simply not needed.
CAFFEINATE := $(shell command -v caffeinate 2>/dev/null && echo -i)

.DEFAULT_GOAL := help
.PHONY: help install run deploy briefing dry all-niches resume test selftest serve listen status stop costs feed app devtool ios-build clean-runs

help:  ## show this help
	@echo "HyperFeed — a daily news briefing, as a podcast episode."
	@echo
	@grep -E '^[a-z-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[1m%-11s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "  override with NICHE=$(NICHE) PORT=$(PORT)"

install:  ## create .venv and install pinned dependencies
	@test -d $(VENV) || python3 -m venv $(VENV)
	@$(PIP) install -q -r requirements.txt
	@test -f .env || { cp .env.example .env && echo "created .env — add your keys"; }
	@echo "ready. next: make selftest"

# --- the dashboard ---------------------------------------------------------

run:  ## start the Prefect dashboard at http://127.0.0.1:4200 (leave running)
	$(VENV)/bin/prefect server start

deploy:  ## register the `dev` deployment so runs can be started from the API (leave running)
	$(CAFFEINATE) $(PY) -m flows.daily --serve

# --- triggering a briefing by hand -----------------------------------------

briefing:  ## one episode: fetch, write, verify, narrate (spends ElevenLabs credit)
	$(CAFFEINATE) $(PY) -m flows.daily --niche $(NICHE)

dry:  ## the same run, stopping at the verified script — spends nothing
	$(CAFFEINATE) $(PY) -m flows.daily --niche $(NICHE) --no-narrate

all-niches:  ## one episode per registered niche
	$(CAFFEINATE) $(PY) -m flows.daily --all-niches

resume:  ## continue the most recent run where it stopped
	$(PY) run.py --resume

# --- checking your work ----------------------------------------------------

test:  ## the test suite
	$(PY) -m pytest tests/ -q

selftest:  ## the whole pipeline against fixtures, zero API calls
	$(PY) run.py --selftest

# --- listening and looking -------------------------------------------------

serve:  ## serve episodes over HTTP so links play (leave this running)
	$(PY) -m publish.serve --port $(PORT)

listen:  ## open the newest episode in a browser (needs `make serve`)
	@url=$$($(PY) -c "from publish import serve; e = serve.episodes(); \
	print(serve.audio_url(e[0]['niche'], e[0]['run_id'], port=$(PORT)) if e else '')"); \
	if [ -z "$$url" ]; then echo "no episode yet — run 'make briefing'"; \
	else echo "$$url"; open "$$url" 2>/dev/null || true; fi

status:  ## what is running right now
	@pgrep -f "[p]refect server start" >/dev/null \
		&& echo "  dashboard  running   http://127.0.0.1:4200" \
		|| echo "  dashboard  stopped   (make run)"
	@pgrep -f "[p]ublish.serve" >/dev/null \
		&& echo "  episodes   running   http://127.0.0.1:$(PORT)" \
		|| echo "  episodes   stopped   (make serve)"
	@pgrep -f "[f]lows.daily --serve" >/dev/null \
		&& echo "  deployment running   morning-briefing/dev" \
		|| echo "  deployment stopped   (make deploy)"

# The BRACKETS are load-bearing. `pkill -f publish.serve` matches the shell
# running this very recipe — its command line contains the pattern — so it
# kills its own parent and the second line never runs. "[p]ublish.serve"
# matches the server and not the literal text here.
stop:  ## stop the dashboard and the episode server
	@pkill -f "[p]ublish.serve" && echo "  episode server stopped" \
		|| echo "  episode server was not running"
	@pkill -f "[f]lows.daily --serve" && echo "  deployment server stopped" \
		|| echo "  deployment server was not running"
	@pkill -f "[p]refect server start" && echo "  dashboard stopped" \
		|| echo "  dashboard was not running"

costs:  ## spend per purpose per run
	$(PY) run.py --costs

feed:  ## print the podcast RSS feed for NICHE
	$(PY) run.py --feed $(NICHE)

# --- the iPhone apps -------------------------------------------------------

# TWO apps, one simulator. `app` is the listener and reads only the podcast
# feed; `devtool` watches the pipeline through Prefect's API. They share
# nothing but the phone they run on.
#
# Simulator only. It shares this Mac's network stack, so 127.0.0.1 in the app
# is 127.0.0.1 here with nothing rebound. A physical iPhone needs the LAN
# address, and `publish/serve.py` binds loopback deliberately — read
# ios/README.md before reaching for a device.
SIM ?= iPhone 17 Pro

app:  ## build and launch HyperFeed, the listening app, in the simulator
	@$(MAKE) -s ios-build PROJECT=HyperFeed BUNDLE=dev.hyperfeed.app

devtool:  ## build and launch the pipeline dev tool in the simulator
	@$(MAKE) -s ios-build PROJECT=HyperFeedDev BUNDLE=dev.hyperfeed.devtool

ios-build:
	xcodebuild -project ios/$(PROJECT).xcodeproj -scheme $(PROJECT) \
		-configuration Debug -destination "platform=iOS Simulator,name=$(SIM)" \
		-derivedDataPath ios/.build/$(PROJECT) build
	@open -a Simulator
	@xcrun simctl boot "$(SIM)" 2>/dev/null || true
	@xcrun simctl install "$(SIM)" \
		ios/.build/$(PROJECT)/Build/Products/Debug-iphonesimulator/$(PROJECT).app
	@xcrun simctl launch "$(SIM)" $(BUNDLE)

# --- housekeeping ----------------------------------------------------------

clean-runs:  ## DELETE every run directory, audio included (asks first)
	@echo "This deletes $$(ls runs 2>/dev/null | wc -l | tr -d ' ') run(s) from runs/, audio included."
	@printf "type 'yes' to confirm: "; read ans; \
	if [ "$$ans" = yes ]; then rm -rf runs/*; echo "cleared"; else echo "left alone"; fi
