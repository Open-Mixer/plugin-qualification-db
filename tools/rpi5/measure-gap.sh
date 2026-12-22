#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# On the Raspberry Pi (root): measure the plugins no rpi5 record covers with `plugin-qualify --out` (the
# documented path of plugin-qualification-db README "Adding measurements"; plugin-qualify-sync 0.25 keeps no probe copy
# and refuses qualification_dir/hostd_port). One plugin-qualify a bundle or CLAP file, grid 48000/128,48000/256,96000/256,
# hosts omx-clap-host + the Pi profiles, --isolate. Zynthian (its engines) is stopped for the run; the device's own
# jack2 (RME, 48000/256) stays up. Restored at the end whatever happens. Resumable (a stamp per item); yield stops at an
# item boundary.
#   measure-gap.sh lock|unlock|run|yield|status
# $H (default /root/rpi5-fill) holds lv2-bundles.txt and clap-files.txt, one path a line (coverage-gap.py --list names
# the plugins; their bundles and files are what is measured). The lock is the Pi's /root/pi-busy. The result,
# $H/grid/b48000-256/qualification and $H/grid/meta, is packaged by tools/rpi5/package-cells.sh <grid> <version>
# <release> <set>-multi, then split per cell by tools/rpi5/split-cells.py convert (the multi set moved out of
# records/ first, or verify counts it).
set -u
H=${H:-/root/rpi5-fill}; OUT=$H/grid; Q=$OUT/b48000-256/qualification; ST=$OUT/stamps
GRID=48000/128,48000/256,96000/256; HOSTS=omx-clap-host,openmixer-pi-4gb,openmixer-pi-8gb
mkdir -p "$Q" "$ST" "$OUT/logs"
# the probe finds an LV2 plugin on LV2_PATH: the device's own lv2_path (plugin-hostd --search-path)
LV2_PATH=$(plugin-hostd --search-path -c /zynthian/config/plugin-hostd.conf | awk '$1=="lv2" && $2=="effective"{print $3}'); export LV2_PATH
CLAP_PATH=$(plugin-hostd --search-path -c /zynthian/config/plugin-hostd.conf | awk '$1=="clap" && $2=="effective"{print $3}'); export CLAP_PATH
log(){ echo "$(date -u +%FT%TZ) $*" | tee -a "$H/run.log"; }
case ${1:-} in
lock) [ -e /root/pi-busy ] && ! grep -q rpi5-fill /root/pi-busy && { echo "BUSY: $(head -1 /root/pi-busy)"; exit 3; }
      printf 'holder: rpi5-fill (rpi5 qualification of the plugins no record covers, 3 cells)\nsince: %s\nby: lane rpi5-fill, restores zynthian on release; yield: $H/measure-gap.sh yield (stops at a plugin boundary)\n' "$(date -u +%FT%TZ)" > /root/pi-busy; echo locked; exit 0;;
unlock) grep -q rpi5-fill /root/pi-busy 2>/dev/null && rm -f /root/pi-busy; echo unlocked; exit 0;;
yield) touch "$H/yield"; echo "yield asked"; exit 0;;
status) tail -3 "$H/run.log"; tail -1 "$H/monitor.log" 2>/dev/null
        echo "items done $(ls "$ST" | wc -l) of $(cat "$H/lv2-bundles.txt" "$H/clap-files.txt" | grep -c .); records $(ls "$Q"/*.qualification.json 2>/dev/null | wc -l)"; exit 0;;
run) ;;
*) echo "measure-gap.sh lock|unlock|run|yield|status"; exit 2;;
esac
grep -q rpi5-fill /root/pi-busy 2>/dev/null || { echo "the lock is not ours: measure-gap.sh lock first"; exit 3; }
rm -f "$H/yield"
m=$OUT/meta; mkdir -p "$m"
tr -d '\0' < /proc/device-tree/model > "$m/model"; uname -r > "$m/kernel"
dpkg-query -W -f '${Package}\t${Version}\n' plugin-qualify plugin-hostd omx-clap-host 'libomx-*' plugin-qualification-db jackd2 2>/dev/null | sort > "$m/packages.tsv"
for r in zynthian-ui zynthian-sys zynthian-webconf zyncoder zynthian-data; do
  printf '%s\t%s\n' "$r" "$(git -C /zynthian/$r rev-parse HEAD 2>/dev/null)"; done > "$m/sources.tsv"
echo "ZynthianOS $(. /etc/os-release; echo "$PRETTY_NAME") with the Open-Mixer zynthian forks on branch plugin-hostd (sources)" > "$m/image"
( while sleep 30; do
    a=$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)
    echo "$(date -u +%FT%TZ) $(vcgencmd measure_temp 2>/dev/null) memavail=${a}M load=$(cut -d' ' -f1 /proc/loadavg) tmp=$(df --output=pcent /tmp | tail -1)" >> "$H/monitor.log"
  done ) & MON=$!
restore(){ kill "$MON" 2>/dev/null
  log "restore: start zynthian"
  systemctl start jack2 a2jmidid mod-ttymidi zynthian plugin-qualify-sync.path plugin-qualify-sync.timer 2>/dev/null
  sleep 5; log "restore: $(systemctl is-active jack2 zynthian mod-ttymidi a2jmidid | tr '\n' ' ')"; }
trap restore EXIT
log "stop Zynthian's engines (jack2 stays, $(jack_samplerate 2>/dev/null)/$(jack_bufsize 2>/dev/null)); grid $GRID"
systemctl stop zynthian plugin-qualify-sync.timer plugin-qualify-sync.path
t0=$(date +%s); n=0
while read -r item; do
  [ -n "$item" ] || continue
  [ -e "$H/yield" ] && { log "yield: stopped at a plugin boundary after $n items; run again to resume"; exit 0; }
  s=$ST/$(echo "$item" | md5sum | cut -c1-12)
  [ -e "$s" ] && [ "$(cut -d" " -f1 "$s")" != 2 ] && continue
  find /tmp -maxdepth 1 -name 'omx-*' -mmin +30 -exec rm -rf {} + 2>/dev/null
  rc=0; timeout 900 plugin-qualify "$item" --out "$Q" --grid "$GRID" --isolate --host-profile "$HOSTS" --format text \
    > "$OUT/logs/$(basename "$item").log" 2>&1 || rc=$?
  echo "$rc $item" > "$s"; n=$((n+1))
  log "item $n rc=$rc $(basename "$item"): $(grep -c 'plugin-qualify: record' "$OUT/logs/$(basename "$item").log") records"
done < <(cat "$H/lv2-bundles.txt" "$H/clap-files.txt")
log "grid done: $n items this run in $(( $(date +%s) - t0 )) s; records $(ls "$Q"/*.qualification.json | wc -l)"
touch "$OUT/b48000-256/done"
