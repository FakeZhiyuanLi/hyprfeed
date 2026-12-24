#!/bin/zsh
# Put main into service on ms1: its own checkout, so that no edit in
# ~/code/hyperfeed reaches a night. Run again for every new version.
set -eu
src=~/code/hyperfeed app=~/.local/share/hyperfeed/app state=~/.local/state/hyperfeed
agents=~/Library/LaunchAgents
if pgrep -qf "hyperfeed\.nightly"; then echo "a night is running: deploy when it is done" >&2; exit 1; fi
mkdir -p $state ${app:h}
[[ -d $app ]] || git clone -q -b main $src $app
git -C $app pull -q --ff-only origin main
cd $app
~/.local/bin/uv sync -q --frozen
db=~/data/hyperfeed/hyperfeed.sqlite3
if [[ -f $db ]]; then sqlite3 $db ".backup '$state/before-deploy.sqlite3'"; fi
.venv/bin/python -m hyperfeed.app.manage migrate --noinput -v 0
for name in reader nightly; do
  label=com.zhiyuan.hyperfeed.$name
  launchctl bootout gui/$UID/$label 2>/dev/null && sleep 2 || true
  cp services/ms1/$label.plist $agents/
  launchctl bootstrap gui/$UID $agents/$label.plist
done
sleep 5
curl -fsS -o /dev/null http://100.120.134.59:8195/ && echo "deployed $(git log -1 --format='%h %s')"
