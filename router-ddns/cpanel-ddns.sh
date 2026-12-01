#!/bin/sh
#
# Keep a cPanel-hosted A record pointing at this router's PPPoE public IP.
#
#   cpanel-ddns.sh            update the record if the WAN IP changed since the last push
#   cpanel-ddns.sh --force    push even if the IP looks unchanged
#   cpanel-ddns.sh --check    verify the token and print the current record; changes nothing
#
# Runs ON the Asus router (stock firmware, BusyBox ash, no jq), from cron every
# 30 minutes — see rearm.sh for how the cron entry survives a reboot.
#
# Why it exists (see router-ddns/README.md):
#   - The ISP re-assigns the IP on every PPPoE re-login; the old CNAME onto Asus
#     DDNS was unreliable, so the A record is now written directly via cPanel UAPI.
#   - The IP is read from the router itself, never from a "what's my IP" service.
#   - A private/CGNAT address is refused, so a half-up link never lands in DNS.
#   - last_ip is only written after cPanel confirms, so a failed run retries.
#
# The API token is read from $DIR/token on every run: rotating it is pasting the
# new token into that file. It is passed to curl on stdin (-K -), so it never
# appears in `ps` or on disk outside that file.
#
set -u

DIR=/jffs/addons/cpanel-ddns
TOKEN_FILE=$DIR/token
CACHE=$DIR/last_ip
TAG=cpanel-ddns

# CPANEL_BASE_URL, CPANEL_USERNAME, ZONE, RECORD, TTL
. "$DIR/config"

log() { logger -t "$TAG" "$*"; echo "$*"; }
die() { log "ERROR: $*"; exit 1; }

b64() { printf %s "$1" | openssl base64 -A; }
unb64() { printf '%s\n' "$1" | openssl base64 -d -A; }

public_ip() {
  ip=$(nvram get wan0_ipaddr)
  case "$ip" in ''|0.0.0.0) ip=$(ip -4 addr show ppp0 2>/dev/null | awk '/inet /{print $2; exit}') ;; esac
  echo "${ip%%/*}"
}

is_public() { # rejects malformed, RFC1918, CGNAT, loopback, link-local, 0/8
  echo "$1" | awk -F. 'NF!=4{exit 1} {for(i=1;i<=4;i++) if($i!~/^[0-9]+$/ || $i>255) exit 1}' || return 1
  case "$1" in
    0.*|10.*|127.*|169.254.*|192.168.*) return 1 ;;
    172.1[6-9].*|172.2[0-9].*|172.3[01].*) return 1 ;;
    100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*) return 1 ;;
  esac
}

api() { # function [curl args...] — prints the JSON body, non-zero on HTTP/transport error
  fn=$1; shift
  printf 'header = "Authorization: cpanel %s:%s"\n' "$CPANEL_USERNAME" "$TOKEN" |
    curl -sS --fail --max-time 30 -K - "$@" "$CPANEL_BASE_URL/execute/DNS/$fn"
}

api_errors() { echo "$1" | sed -n 's/.*"errors":\[\([^]]*\)\].*/\1/p'; }

field() { # json_line key — scalar value, quotes stripped
  echo "$1" | sed -n "s/.*\"$2\":\"\{0,1\}\([^\",}]*\).*/\1/p"
}

data_b64() { # json_line — the record's data_b64 array, one base64 item per line
  echo "$1" | sed -n 's/.*"data_b64":\[\([^]]*\)\].*/\1/p' | tr -d '"' | tr ',' '\n'
}

load_zone() { # sets SERIAL, A_LINES, CNAME_LINES, CURRENT
  json=$(api parse_zone --get --data-urlencode "zone=$ZONE") || die "parse_zone: HTTP request failed (bad token or host?)"
  echo "$json" | grep -q '"status":1' || die "parse_zone: $(api_errors "$json")"

  # parse_zone stores names as written in the zone file: relative or fully qualified.
  names="$(b64 "$RECORD") $(b64 "$RECORD.$ZONE.") $(b64 "$RECORD.$ZONE")"
  SERIAL= A_LINES= CNAME_LINES= CURRENT=
  records=$(echo "$json" | sed 's/},{/}\n{/g')
  while IFS= read -r rec; do
    type=$(field "$rec" record_type)
    if [ "$type" = SOA ]; then
      SERIAL=$(unb64 "$(data_b64 "$rec" | sed -n 3p)")
      continue
    fi
    dname=$(field "$rec" dname_b64)
    case " $names " in *" $dname "*) ;; *) continue ;; esac
    line=$(field "$rec" line_index)
    value=$(unb64 "$(data_b64 "$rec" | sed -n 1p)")
    case "$type" in
      A) A_LINES="$A_LINES $line"; CURRENT="$CURRENT $value" ;;
      CNAME) CNAME_LINES="$CNAME_LINES $line"; CURRENT="$CURRENT CNAME:$value" ;;
    esac
  done <<EOF
$records
EOF
  [ -n "$SERIAL" ] || die "parse_zone: no SOA serial found in zone $ZONE"
}

write_record() { # ip — first A line is edited, any other A/CNAME on the name is removed
  rec="\"dname\":\"$RECORD\",\"ttl\":$TTL,\"record_type\":\"A\",\"data\":[\"$1\"]"
  set -- --data-urlencode "zone=$ZONE" --data-urlencode "serial=$SERIAL"
  edit=
  for li in $A_LINES; do
    if [ -z "$edit" ]; then edit=$li; else set -- "$@" --data-urlencode "remove=$li"; fi
  done
  for li in $CNAME_LINES; do set -- "$@" --data-urlencode "remove=$li"; done
  if [ -n "$edit" ]; then
    set -- "$@" --data-urlencode "edit={\"line_index\":$edit,$rec}"
  else
    set -- "$@" --data-urlencode "add={$rec}"
  fi
  json=$(api mass_edit_zone "$@") || die "mass_edit_zone: HTTP request failed"
  echo "$json" | grep -q '"status":1' || die "mass_edit_zone: $(api_errors "$json")"
}

mode=${1:-}
case "$mode" in ''|--force|--check) ;; *) echo "usage: $0 [--force|--check]" >&2; exit 2 ;; esac

TOKEN=$(tr -d ' \t\r\n' < "$TOKEN_FILE" 2>/dev/null)
[ -n "$TOKEN" ] || die "no token in $TOKEN_FILE"

if [ "$mode" = --check ]; then
  load_zone
  echo "token OK; $RECORD.$ZONE =${CURRENT:- (no A/CNAME record)}; serial $SERIAL; WAN $(public_ip)"
  exit 0
fi

ip=$(public_ip)
is_public "$ip" || die "WAN address '$ip' is not a public IPv4, not publishing"

last=$(cat "$CACHE" 2>/dev/null)
[ "$mode" != --force ] && [ "$ip" = "$last" ] && exit 0

load_zone
if [ -z "$CNAME_LINES" ] && [ "$(echo $CURRENT)" = "$ip" ]; then
  log "$RECORD.$ZONE already $ip"
else
  write_record "$ip"
  log "$RECORD.$ZONE:${CURRENT:- (none)} -> A $ip"
fi
echo "$ip" > "$CACHE"
