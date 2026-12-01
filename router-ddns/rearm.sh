#!/bin/sh
#
# Make sure the cpanel-ddns cron entry exists. Stock Asus firmware keeps /jffs
# across a reboot but not the crontab, and has no boot hook (script_usbmount is
# gone from this firmware), so the Pi calls this over SSH every 30 minutes —
# see rpi5.crontab. It is that SSH key's forced command, so it takes no input.
#
# Quiet no-op when the entry is already there; after a reboot it re-adds it and
# runs one update, since a reboot usually comes with a new PPPoE IP.
#
DIR=/jffs/addons/cpanel-ddns

cru l | grep -q '#cpanel-ddns#$' && exit 0

cru a cpanel-ddns "*/30 * * * * $DIR/cpanel-ddns.sh"
logger -t cpanel-ddns "cron re-armed (every 30 min)"
echo "cron re-armed"
"$DIR/cpanel-ddns.sh" </dev/null >/dev/null 2>&1 &
