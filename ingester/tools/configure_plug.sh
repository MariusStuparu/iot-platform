#!/usr/bin/env bash
#
# Apply this platform's Zigbee reporting intervals to a Sonoff S60ZBTPF plug.
#
#   ./ingester/tools/configure_plug.sh <z2m_friendly_name>
#   just configure-plug <z2m_friendly_name>
#
# Runs LOCALLY (needs kubectl + python3). Only mosquitto_pub/sub run in-cluster,
# because the mosquitto image has no python3 — a previous version of this script
# ran entirely in the pod and its verification step silently returned empty,
# which would have burned three retries per attribute on a check that could
# never pass.
#
# Why it exists (see ingester/README.md § Migrating a plug):
#   - Z2M reports on a timer, so an unconfigured plug costs ~43k rows/day.
#   - Pairing and firmware updates reset configured_reportings to the converter
#     defaults, so this has to be re-run after every re-pair or OTA.
#   - configure_reporting fails transiently on this hardware ("Bind ... failed",
#     "ZCL command ... timed out"), and a `status: ok` is NOT proof the config
#     stuck. Every attribute is therefore read back from bridge/devices before
#     moving on, and retried up to 3 times with a pause.
#
# Run it only after the device's OTA has finished (update.state != "updating")
# and the plug has had ~a minute to come back, or the post-flash reboot will
# discard everything applied.
#
set -u

DEV="${1:?usage: configure_plug.sh <z2m_friendly_name>}"
NS="${NS:-iot}"
K="kubectl -n $NS exec deploy/mosquitto --"
KI="kubectl -n $NS exec -i deploy/mosquitto --"
REQ='zigbee2mqtt/bridge/request/device/configure_reporting'
RESP='zigbee2mqtt/bridge/response/device/configure_reporting'

verify() { # attr min max
  $K timeout 25 mosquitto_sub -h localhost -p 1883 -t 'zigbee2mqtt/bridge/devices' -C 1 2>/dev/null \
  | python3 -c "
import sys, json
dev, attr, mn, mx = sys.argv[1:5]
for d in json.load(sys.stdin):
    if d.get('friendly_name') != dev: continue
    for ep, c in d.get('endpoints', {}).items():
        for r in c.get('configured_reportings', []):
            if r.get('attribute') == attr:
                got = (r.get('minimum_report_interval'), r.get('maximum_report_interval'))
                print('VERIFIED' if got == (int(mn), int(mx)) else f'MISMATCH got={got}')
                sys.exit(0)
print('ABSENT')
" "$DEV" "$1" "$2" "$3"
}

apply() { # attr body min max
  local attr="$1" body="$2" mn="$3" mx="$4" out v
  for try in 1 2 3; do
    out=$($KI sh -s <<EOF
mosquitto_sub -h localhost -p 1883 -t '$RESP' -C 1 > /tmp/r.txt 2>&1 &
sleep 1
mosquitto_pub -h localhost -p 1883 -t '$REQ' -m '$body'
wait
cat /tmp/r.txt
EOF
)
    if grep -q '"status":"ok"' <<<"$out"; then
      v=$(verify "$attr" "$mn" "$mx")
      echo "  $attr: ok (attempt $try) -> $v"
      [ "$v" = "VERIFIED" ] && return 0
    else
      echo "  $attr: FAILED (attempt $try) $(grep -o '"error":"[^"]*"' <<<"$out" | cut -c1-120)"
    fi
    sleep 45
  done
  echo "  $attr: GIVING UP after 3 attempts"
  return 1
}

body() { # cluster attr min max [change]
  local extra=""
  [ $# -ge 5 ] && extra=",\"reportable_change\":$5"
  printf '{"id":"%s","endpoint":"1","cluster":"%s","attribute":"%s","minimum_report_interval":%s,"maximum_report_interval":%s%s}' \
    "$DEV" "$1" "$2" "$3" "$4" "$extra"
}

echo "configuring reportings for '$DEV'"
rc=0
# onOff's 900s maximum is the deliberate one: a guaranteed 15-minute report even
# when nothing changes. The ingester's change filter drops it (zero rows), but it
# keeps ingester_last_plug_update_timestamp_seconds fresh, so plug liveness does
# not depend on the device's incidental chattiness.
apply onOff                 "$(body genOnOff             onOff                0   900   1)"   0   900   || rc=1
apply acCurrentPowerValue   "$(body customClusterEwelink acCurrentPowerValue  150 65000 0)"   150 65000 || rc=1
apply acCurrentCurrentValue "$(body customClusterEwelink acCurrentCurrentValue 150 65000 2)"  150 65000 || rc=1
apply currentSummDelivered  "$(body seMetering           currentSummDelivered 150 3600  257)" 150 3600  || rc=1
apply energyToday           "$(body customClusterEwelink energyToday          300 3600  50)"  300 3600  || rc=1
apply energyMonth           "$(body customClusterEwelink energyMonth          600 3600  50)"  600 3600  || rc=1
apply energyYesterday       "$(body customClusterEwelink energyYesterday      600 3600  50)"  600 3600  || rc=1
echo "done"
exit $rc
