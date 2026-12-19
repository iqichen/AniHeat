#!/usr/bin/env bash
# 首次部署在目标根目录运行。已上线的实例只执行检查。
set -euo pipefail
cd "$(dirname "$0")/.."
root="$(pwd -P)"
[[ "$root" == /home/aniheat/aniheat && "$(id -un)" == aniheat ]] || exit 2
mode=${1:---check}
[[ "$mode" == --check || "$mode" == --activate ]] || exit 2
umask 077
mkdir -p cache data proxy
export PYTHONDONTWRITEBYTECODE=1
python=.venv/bin/python
"$python" -c 'from anidb import CATALOG, HEAT, ECHO
for path in (CATALOG, CATALOG.with_name("covers.db"), HEAT, ECHO):
    if not path.is_file():
        raise SystemExit(f"缺少 {path}")'
for file in admin.env data/tuning.json frontend/dist/index.html; do
    test -s "$file" || { echo "缺少 $file"; exit 1; }
done
chmod 600 admin.env
"$python" -m pip check
"$python" -m scripts.weekly --check
"$python" -m scripts.maintenance.health_check
sudo -n systemd-analyze verify scripts/systemd/*.service scripts/systemd/*.timer
if systemctl is-active --quiet aniheat.service; then
    "$python" -m scripts.check --admin
    "$python" -m scripts.check --url https://aniheat.dev
    exit 0
fi
test_unit=aniheat-check
sudo -n systemd-run --quiet --collect --unit="$test_unit" --uid=aniheat \
    --working-directory="$root" -p EnvironmentFile="$root/admin.env" -p UMask=0077 \
    "$root/$python" -B -u serve.py --host 127.0.0.1 --port 18765
stop_test() { sudo -n systemctl stop "$test_unit" || true; }
trap stop_test EXIT
"$python" -m scripts.check --url http://127.0.0.1:18765 --admin --wait 180
stop_test
trap - EXIT
[[ "$mode" == --activate ]] || exit 0
sudo -n install -m 644 scripts/systemd/* /etc/systemd/system/
sudo -n systemctl daemon-reload
sudo -n systemctl start aniheat.service
"$python" -m scripts.check --admin --wait 90
"$python" -m scripts.check --url https://aniheat.dev --wait 60
sudo -n systemctl enable aniheat.service
sudo -n systemctl enable --now aniheat-weekly.timer
systemctl list-timers aniheat-weekly.timer --no-pager
