# router-ddns

Keeps the `home.example.com` **A record** pointing at the home connection's public IP by
writing it directly through the cPanel UAPI. It runs on the Asus RT-AXE7800 router
itself, from cron every 30 minutes.

It replaces the previous setup: a CNAME `home.example.com → myrouter.asuscomm.com` onto
Asus DDNS, which proved unreliable. The ISP uses PPPoE and hands out a new IP on every
re-login.

## How it works

```
cron (*/30) ──▶ cpanel-ddns.sh
                 ├─ IP = nvram wan0_ipaddr (ppp0)      ← read locally, no "what's my IP" service
                 ├─ refuse private / CGNAT / malformed
                 ├─ IP == last_ip ? → exit (no API call)
                 ├─ UAPI DNS::parse_zone   → SOA serial + line(s) for `home`
                 ├─ UAPI DNS::mass_edit_zone
                 │     edit first A line, remove any CNAME / extra A on the name
                 │     (or add the A record if none exists)
                 └─ write last_ip only after cPanel answers status:1
```

- **The first run replaces the CNAME.** A CNAME and an A record cannot coexist on one
  name, so the CNAME is removed and the A record added in a single `mass_edit_zone`
  call. No separate cutover step is needed.
- **Failures retry.** `last_ip` is written only after a confirmed edit, so a failed run
  (cPanel down, bad token) is retried 30 minutes later.
- **Logging** goes to the router syslog under the tag `cpanel-ddns`. Only changes and
  errors are logged; an unchanged IP is silent. To read the log:
  `ssh -p 2222 admin@192.168.0.1 'grep cpanel-ddns /jffs/syslog.log'`.
- **Reconnects are not instant.** Stock firmware offers no hook that fires on a WAN
  reconnect, so after a re-login the record can lag by up to 30 minutes.

## Files on the router (`/jffs/addons/cpanel-ddns/`)

| File             | What                                                         | In repo |
|------------------|--------------------------------------------------------------|---------|
| `cpanel-ddns.sh` | the updater (`--check`, `--force`)                           | yes     |
| `rearm.sh`       | re-adds the cron entry if missing; called by the Pi over SSH | yes     |
| `config`         | cPanel URL + username, zone, record, TTL — no secrets        | yes     |
| `token`          | cPanel API token, mode 600                                   | **never** |
| `last_ip`        | the last IP cPanel confirmed                                 | no      |

## Install / update

```bash
just deploy-router-ddns
```

The recipe copies the three repo files to the router, creates an empty `token` with
mode 600, arms the router's cron, and installs `rpi5.crontab` into the Pi's user crontab
(it replaces only its own lines there). Re-running it is safe: it never touches `token`
or `last_ip`.

## Surviving a reboot: the Pi re-arms it

On **stock** Asus firmware (Merlin does not support this router), `/jffs` survives a
reboot but the crontab does not, and there is no boot or WAN-up script hook. Two
approaches were tried and ruled out on 3.0.0.4.388_25206:

- **`nvram script_usbmount`** (run a command on USB mount) no longer exists. The
  string is absent from `/sbin/rc`, and a value set with `nvram commit` was wiped.
- **"Network apps"** in the UI only turns on Samba/DLNA. The only stick-based script
  runner is Download Master's `asusware.arm`, which is not installed and was not pursued.

Instead, `rpi5-server` runs `rearm.sh` over SSH every 30 minutes from the **user**
crontab of `pi`, which needs no sudo and runs at boot without a login. `rearm.sh` is
a quiet no-op while the entry exists. After a router reboot it re-adds the entry and
runs one update, because a reboot usually brings a new PPPoE IP. The worst-case gap
after a reboot is therefore about 30 minutes for re-arming, plus up to 30 minutes for
the next scheduled run, unless the IP changed, in which case the update is immediate.

The Pi uses a dedicated key, `~/.ssh/router_rearm` (ed25519). The router's Authorized
Keys entry restricts it to that one script:

```
command="/jffs/addons/cpanel-ddns/rearm.sh",no-port-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAA… rpi5 router-ddns rearm
```

That key can therefore not open a shell or read the token. This was verified: asking it
to `cat` the token ran `rearm.sh` instead. If the Pi is down when the router reboots,
re-arm by hand: `ssh -p 2222 admin@192.168.0.1 /jffs/addons/cpanel-ddns/rearm.sh`.

To check that cron is armed: `ssh -p 2222 admin@192.168.0.1 cru l`.

## Rotating the API key

1. In cPanel, go to **Security → Manage API Tokens** and create a new token.
2. Paste it into the router:
   ```bash
   ssh -p 2222 admin@192.168.0.1 'umask 077; cat > /jffs/addons/cpanel-ddns/token'
   # paste the token, press Enter, then Ctrl-D
   ```
3. Confirm the new token works without changing DNS:
   `ssh -p 2222 admin@192.168.0.1 /jffs/addons/cpanel-ddns/cpanel-ddns.sh --check`
4. Revoke the old token in cPanel.

The script reads `token` on every run, so nothing needs restarting. The token is handed
to `curl` on stdin (`-K -`), so it never appears in `ps` output.

## Gotchas

- **`sh` on this router is not a shell.** `/usr/sbin/sh` comes before `/bin/sh` in the
  PATH, and it is a Broadcom memory peek/poke tool (`dw`/`sh`/`sb`). `ssh router 'sh -s'`
  therefore segfaults instead of running anything. Use `/bin/sh` explicitly, or execute
  the scripts directly; their shebang is `/bin/sh`.
- **The router's USB port only mounts FAT32/NTFS/HFS+/ext*.** An exFAT stick is
  detected but never mounted.
- **No `jq`, no `base64`, no `mktemp`.** The JSON is picked apart with `sed`, and base64
  goes through `openssl base64 -A`.
- **LAN clients never see this record.** Pi-hole answers for the name itself
  (`/etc/pihole/pihole.toml`): `dns.hosts` maps `home.example.com → 192.168.0.150` (NAS),
  and `misc.dnsmasq_lines` has `address=/home.example.com/192.168.0.219`, which sends every
  *subdomain* to the Pi (Traefik). The hosts entry wins for the exact name, so the cutover
  from CNAME to A changed nothing on the LAN.
