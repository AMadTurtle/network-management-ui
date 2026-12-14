# NetHub

Central monitoring and configuration for mixed-vendor networks: Ubiquiti, Delta, Quanta, Netgear, OpenWrt and Cisco.

## What it does

| | |
|---|---|
| **Monitor** | Up/down (ICMP, then SNMP, then TCP), latency, uptime, per-port link state, throughput, errors and discards. Alerts on device down, link flaps, error bursts, reboots, config changes. |
| **Configure** | Jinja2 templates rendered per device (device + group + extra variables) and pushed to many devices at once. **Dry-run is the default.** Every real push first takes a backup, then records a job. |
| **Back up** | Scheduled and on-demand running-config backups, stored only when changed, with diffs. |
| **Discover** | Scan a subnet; with SNMP credentials the platform is guessed from sysDescr/sysObjectID. |
| **Integrate** | REST API with bearer tokens; Prometheus endpoint at `/metrics`. |

## VLANs, clients, SNMP pages

* **VLANs**: VLAN IDs, names and tagged/untagged ports per device, read over SNMP (Q-BRIDGE-MIB; Cisco VTP names as fallback) every 15 min. Flags a VLAN ID that has different names on different switches. Creating or changing VLANs is done with templates (a sample is included).
* **Clients**: one row per client MAC. Sources: switch MAC tables (BRIDGE/Q-BRIDGE), router/firewall ARP caches (gives the IP), UniFi controller (wireless + wired clients, hostnames), OpenWrt/EdgeOS ARP and DHCP leases. A client is shown on the *edge* port that has learned the fewest MACs, so trunk ports do not hide where a device really is; MACs seen only on a port with 24+ MACs are marked "uplink". Collected every 5 min. CSV export included.
* **SNMP**: which credential each device uses, live test, sysName/location/contact as reported by the device, bulk credential assignment. Secrets are never displayed.

Limits: Cisco IOS keeps per-VLAN MAC tables behind community-string indexing (`community@vlan`), which is not read, so Cisco switches may show few or no wired clients through SNMP alone; the ARP cache of the Cisco router/L3 switch still supplies IP-to-MAC. Switches that do not implement the bridge MIBs return no VLAN/client data and the page says why.

## Adopting devices and enabling SNMP

Select devices on the SNMP page, the Discovery page or a device page and choose **Enable SNMP...**. NetHub logs in over SSH,
enables SNMP (v2c everywhere; v3 on Cisco-style CLIs), checks that the device answers, then saves an encrypted credential
and starts monitoring. A blank community generates a random one, shown once. Dry run is the default and shows the exact commands
with secrets masked. Anything not verified saves nothing. Every real run takes a config backup first.

- Supported: Cisco IOS, Delta CLI, Quanta, Netgear, EdgeSwitch, EdgeOS, OpenWrt (installs `snmpd`, so it needs internet access).
- Unknown CLI dialect? Set the device var `cli_snmp_lines` to override the commands.
- UniFi has no SNMP adopt path; enable SNMP in the controller.

## Making VLAN names match

On the VLANs page, **Sync VLAN names...** lists every VLAN whose name differs between devices, with the most common name
pre-filled (editable). It renames the VLAN on each device that differs, after a config backup, and dry run is the default.
VLAN 1 and 1002-1005 are never touched. CLI switches accept letters, digits, `_ . -` only (max 32); UniFi names are changed
on the controller. Cisco uses `vlan N` / `name X`; Quanta, Delta, Netgear and EdgeSwitch use `vlan database` / `vlan name N X`
(check the dry run first; override per device with the `cli_vlan_rename_lines` variable, using `{vid}` and `{name}`).

## WiFi

The **WiFi** page lists every SSID and radio on your UniFi controllers and OpenWrt access points (read live), and lets you
create or edit SSIDs (name, passphrase, WPA2/WPA3/open, VLAN or network, hidden, enabled, band) and change radio channel,
width and transmit power. Pick several devices in the SSID dialog to put the same SSID and passphrase on all of them; an SSID
that already exists is updated, otherwise it is created. Dry run is the default, real runs take a config backup first, and
passphrases are never stored, logged or echoed. Only fields you change are sent.

- UniFi: WLANs and AP radios are changed through the controller API; the VLAN must already exist as a network there. Enterprise
  (802.1X) and WEP SSIDs are shown but not edited. Not tested against every controller version: check the dry run.
- OpenWrt: changes the `wireless` UCI config, then `wifi reload` (clients reconnect). Use the OpenWrt network/interface name
  (for example `lan`, `guest`) instead of a VLAN id.
- SSIDs allow letters, digits, spaces and common punctuation; no quotes, backslash, `$` or backtick (they end up in shell/JSON).
- Existing OpenWrt config backups (`uci export`) contain WiFi keys, as before: restrict who can read backups.

## Clients tab

**Clients** lists connected end devices only (PCs, phones, printers, cameras, IoT). Network gear is hidden: anything seen with the
IP of a device NetHub manages, UniFi devices read through their controller, and anything you mark with the **Network gear**
button on a row (a switch or AP NetHub does not manage, say). **Not gear** reverses a wrong guess. Tick **include network gear** to see
everything.

## Interfaces tab

**Interfaces** shows every configured device as a collapsible section with all of its ports: admin and link state, speed,
in/out rate, new and total errors and discards. Search by port or description, filter to down / errored / disabled ports, and
export CSV. Devices with no interface data are still listed, with the reason (no SNMP credential yet, or a reachability-only
device type).

## Matrix alerts

**Settings -> Notifications** relays NetHub events (device down/up, link down, interface errors, WAN down, config changes at
the "Everything" level) to a Matrix room. Create a bot account, invite it to an **unencrypted** room, and paste the bot's
access token. Choose what to send (critical only, warning and up, or everything; recoveries optional) and use **Save and send
test message** to check it. The token is stored encrypted and is never shown again or logged. Delivery runs in the background
so a slow homeserver never delays polling; at most 20 messages per minute are sent (extras are counted and mentioned in the
next message). The last delivery result, including any error, is shown on the page. End-to-end encrypted rooms are not supported.

## Discord alerts

The **Notifications** tab also has a Discord card. Create a webhook (channel settings -> Integrations -> Webhooks), paste the
URL, pick the level and use **Save and send test message**. Messages are coloured embeds by severity. `@everyone` / `@here`
and markdown in device names cannot ping anyone or format the text. The webhook URL contains a secret token, so it is stored
encrypted, never returned by the API and masked in any error shown. Rate limit: 20 messages a minute per channel.

## Platform support (read this)

NetHub talks to devices with SNMP (net-snmp tools) and SSH (paramiko). The driver for each platform is a small Python class; these are **best-effort and need a smoke test against your real firmware**:

| Driver | Monitor | Backup / push | Notes |
|---|---|---|---|
| `cisco_ios` | SNMP | SSH CLI | IOS / IOS-XE / NX-OS style prompts |
| `delta_cli` | SNMP | SSH CLI | MulanV2 / FASTPATH-style CLI (`configure`) |
| `quanta_cli` | SNMP | SSH CLI | QuantaMesh (FASTPATH/ICOS-style) |
| `netgear_cli` | SNMP | SSH CLI | M-series. Web-only "Smart" switches: SNMP monitoring only (use a credential without username) |
| `ubiquiti_edgeswitch` | SNMP | SSH CLI | |
| `aruba_os` | SNMP | SSH CLI | ArubaOS-Switch / HP ProCurve (2530, 2540, 2930, 3810, 5400R). Handles the "Press any key to continue" splash. `snmp-server community "X" operator` |
| `aruba_cx` | SNMP | SSH CLI | AOS-CX (6000/6100/6200/6300/6400/8xxx). Also enables SNMP on a VRF (`snmp-server vrf default`; set var `snmp_vrf` for another) |
| `ubiquiti_edgeos` | SNMP or `/proc/net/dev` | SSH (vbash) | EdgeRouter |
| `ubiquiti_unifi` | controller API | settings backup; import adopted devices | no push, by design. On a UDM / UDM Pro / UCG the controller device also shows the gateway's own ports (LAN, SFP+, **WAN**) and a WAN card (IP, gateway, DNS, ISP, latency, speed test); a WAN link going down raises a warning |
| `openwrt_ssh` | SSH or SNMP | `uci export` / `uci batch` | |
| `opnsense` | REST API (no SNMP needed) | `config.xml` download; no push, by design | API key as username, secret as password. Interfaces + traffic, VLANs, ARP clients, gateway health. Needs read privileges (Diagnostics, Interfaces, Firmware, Backup). Backups contain secrets: restrict access |
| `snmp`, `generic` | SNMP / ping | - | anything else |

Command differences between firmware versions are handled per device without code. Put overrides in the device's **Variables**:
`{"cli_show_config": "show running-config all", "cli_save_cmd": "copy running-config startup-config", "cli_paging": ["terminal length 0"]}`

## Adding a platform (no rebuild)

Drop a file into `/var/lib/nethub/plugins/` and `nethubctl restart`:

```python
from nethub.drivers import register
from nethub.drivers.cli import CliDriver

@register
class AcmeSwitch(CliDriver):
    key, vendor, label = "acme_os", "Acme", "Acme OS switch"
    hints = ("acme",)                       # sysDescr substrings used by Discovery
    show_config = "display current-configuration"
    config_enter, config_exit = ["system-view"], ["return"]
    save_cmd = "save force"
```
Override `identify()`, `interfaces()`, `get_config()`, `push()` or `check()` for non-CLI platforms.

## Scaling

* Polling runs in a separate process from the web UI. `nethubctl shards N` starts N poller processes; each owns devices with `id % N == i`. Each uses a thread pool (Settings -> Polling -> threads).
* Per poll an SNMP device costs one `snmpbulkwalk`. One process with 32 threads comfortably handles several hundred devices at a 60 s interval; raise threads/shards beyond that.
* Storage is SQLite (WAL). Time-series are kept at device level (traffic, latency, errors); per-port values are latest-only, which keeps the database small. For very large estates (thousands of devices, long retention) scrape `/metrics` into Prometheus/Grafana and treat NetHub as the control plane.

## Security model

* Device credentials are encrypted with a Fernet key at `/etc/nethub/secret.key` (**back it up**; losing it makes stored credentials unreadable). Secrets are never returned by the API.
* Roles: admin (read/write) and viewer (read-only). Mutations need the `X-NetHub` header or a bearer token (CSRF defence). Login attempts are rate limited.
* **Old switch firmware** (many Delta/Quanta/older Cisco-class switches only offer DSA/RSA-SHA1 host keys, SHA-1 key exchange and CBC ciphers): NetHub tries modern SSH algorithms first and automatically retries with the legacy ones when the device refuses, and remembers which hosts need it. Force it per device with `{"ssh_legacy": true}`, or forbid it with `{"ssh_legacy": false}`. This is why paramiko is pinned below 4.0 (4.0 removed DSA support). Legacy algorithms are weaker; keep such devices on a management network.
* SSH host keys are trusted on first use and stored in `/var/lib/nethub/known_hosts`; a changed key is refused.
* Internal networks: **Settings -> Polling** has two switches. *Verify HTTPS certificates* is **off by default** (self-signed/mismatched certs are accepted, e.g. for UniFi). *Verify SSH host keys* can be turned off to accept changed keys. Per device, the variables `{"verify_tls": true}` / `{"verify_hostkey": false}` override the global setting.
* Services run unprivileged under systemd sandboxing, with only `CAP_NET_RAW` (for ping).
* Put NetHub on a management network; it holds the keys to your switches.

## Operations

```
nethubctl status | logs | restart | backup
nethubctl passwd USER | adduser USER [admin|viewer]
nethubctl shards N
sudo ./install.sh              # re-run the installer file to upgrade (config, data and keys are kept)
sudo ./install.sh --uninstall [--purge]
```

On Proxmox: a small VM (2 vCPU / 2 GB / 16 GB) or an LXC container with Ubuntu 26.04 is plenty. Give it an interface on your management VLAN.


## LLDP / CDP neighbors

The Interfaces page and each device's Interfaces tab show the neighbor seen on every port (remote system name, remote port; hover for
description and chassis ID). Collected every 5 minutes over SNMP from the LLDP-MIB (CDP as a fallback on Cisco gear) and, for UniFi
devices, from the controller's `lldp_table`. OpenWrt / OPNsense only show neighbors if they run `lldpd` with its SNMP agent.
Switches must have LLDP enabled (it is on by default on most; on ArubaOS-CX / Cisco check `lldp run`).

## Export SNMP settings for NetBox

SNMP page -> **Export for NetBox...** (or `GET /api/export/snmp?format=...`). NetBox has no native SNMP fields, so settings travel as
custom fields (`cf_snmp_*`) on devices:

1. `netbox-fields` - custom field definitions CSV (import under Customization -> Custom Fields; NetBox 4.x `object_types`, 3.x `content_types`).
2. `netbox-devices` - devices CSV with the SNMP custom fields (Devices -> Import). NetBox requires role, device type and site to
   already exist; the dialog lets you set defaults used when a device has no model/site.
3. `json` - everything, for scripts or the NetBox API.

Secrets (communities, v3 passphrases) are **not** exported unless an admin ticks "Include secrets"; that export is logged as a
warning event. Cells that start with `= + - @` are prefixed with `'` so spreadsheets cannot run them as formulas.

### Pushing LLDP configuration

Interfaces page -> **Push LLDP config...** (or a device's **Push LLDP...** action, or `POST /api/lldp/push`
`{device_ids, enable, dry_run}`) turns LLDP on or off globally over SSH. Dry run is the default; a real run backs the
config up first, saves it afterwards, and is recorded as a job and event.

Built-in commands: Cisco IOS `lldp run`, Aruba AOS-CX `lldp`. Other CLI switches (Delta, Quanta, Netgear, EdgeSwitch,
ArubaOS-Switch) usually have LLDP on by default and their enable syntax differs per firmware, so NetHub does not guess:
check `lldp ?` on the switch and set the device variable, e.g.
`{"cli_lldp_lines": {"enable": ["lldp transmit"], "disable": ["no lldp transmit"]}}`. UniFi, OpenWrt, EdgeOS and OPNsense
are not supported (UniFi has LLDP on by default).

## Network analysis and fixes

**Analysis** page (`GET /api/analysis`) looks for things that throttle the network, from two sources:

- Live interface data: links above 70 % (warning) / 90 % (critical) utilisation, ports accumulating errors or dropping packets,
  and link-speed mismatches (a port and its LLDP neighbor, when the neighbor is also a NetHub device, running at different speeds).
- The latest config backup of each device: spanning tree disabled per VLAN, legacy PVST, IGMP snooping off, debug-level console
  logging, and ports hard-coded to 10/100 or half duplex. Devices without a backup are listed as skipped (run a backup first).

Findings with a known-safe fix show the commands; tick them and **Push selected fixes...** (`POST /api/analysis/fix {ids, dry_run}`).
Dry run is the default, commands are derived on the server from a fresh analysis (the API never accepts command text), the device
is backed up first, the config is saved after, and each run is a job + event. Fixes that briefly disrupt traffic (STP mode change,
link renegotiation) are marked. Automatic fixes exist for Cisco IOS-style syntax only; other platforms get the finding as advice.
Traffic-based findings (saturation, errors, speed mismatch) are advice only - they need cabling or capacity changes, not a config line.

## Proxmox VE

Driver `proxmox` (read-only, HTTPS API on port 8006). Create an API token (Datacenter -> Permissions -> API Tokens; a read-only user with the
`PVEAuditor` role is enough) and save a credential with `user@realm!tokenname` as username and the token secret as password. Add the host
(any cluster node; device var `node` picks another) with that credential.

- **Interfaces**: bridges, bonds, VLAN and physical interfaces with link state and addresses. The API has no traffic counters: add an SNMP
  community to the same credential (and install `snmpd` on the host) to get speeds, counters, errors and LLDP neighbors.
- **VLANs**: VLAN interfaces plus the VLAN tags used by guest NICs (guests show as untagged members, the bridge as tagged).
- **Clients**: every VM / container NIC with MAC, bridge, VLAN tag, hostname and static IP, so guests show up on the Clients page.
- **Guests**: every VM and container of the cluster (status, CPU, memory, disk, uptime, tags, NICs with bridge/VLAN/IP) on the **Guests** page and in a **Guests** tab on each Proxmox host, refreshed every 5 minutes.
- **Backups / diff**: the network configuration and all guest NIC settings as text; changes appear as config diffs.
- **Alerts**: a cluster node going offline or the cluster losing quorum.

Not verified against a real Proxmox host (tested against the documented API shapes with mocked replies). No configuration push.

## APC UPS

Driver `apc` (SNMP only, read-only) for APC / Schneider UPS units with a Network Management Card (PowerNet-MIB). Enable SNMP on the card,
assign an SNMP credential, and NetHub shows model, firmware, battery charge, runtime and load in the device description and alerts on:
running on battery, low battery, battery needs replacing, output off, bypass mode, runtime under 10 min, charge under 50 %, load at 80 %+.
Thresholds can be changed per device with the variables `apc_runtime_warn`, `apc_capacity_warn`, `apc_load_warn`. APC PDUs and cooling units are
monitored for reachability and interfaces only (their outlet and phase readings are not read). Tested with mocked SNMP replies, not a real UPS.

## Phones and tablets

The UI is responsive: on screens under 820 px the sidebar becomes a top bar with a menu button, forms open as bottom sheets, touch targets are
larger, and on phones (under 640 px) tables turn into one card per row (name first, then label/value pairs). Nothing scrolls sideways.
Tooltips (e.g. the LLDP neighbor description) need a mouse; everything else works by touch.

## Updates and hardening
`nethubctl update status|check|apply|rollback|mode off|notify|auto`, or Settings -> Updates in the UI. Updates are signature-verified and roll back on failure; see [SECURITY.md](SECURITY.md) for the trust model and the one-time signing-key setup. Without a pinned signing key, updates are never applied.

## Configure tab
Each device has a **Configure** tab listing what it can be configured for: guided flows (SNMP, LLDP, backup, config templates, VLANs, WiFi, per-driver support shown) and quick settings (hostname, NTP, syslog). Quick settings are dry run first, back up the config, validate the value, and are logged. Built-in commands exist only for Cisco IOS (not yet verified on real hardware); other CLI platforms use the device variable `cli_feature_lines`, e.g. `{"ntp": ["sntp server {value}"], "ntp_remove": ["no sntp server {value}"]}`.

### Aruba switch configuration suite
On ArubaOS-Switch (ProCurve) and AOS-CX devices the Configure tab adds a full set of operations, grouped as System (hostname, DNS, NTP, syslog, SSH), VLANs (create/rename/delete, untagged/tagged/native membership, remove), Ports (description, enable/disable, PoE), Layer 2 (spanning tree, edge ports, LACP, DHCP snooping) and Layer 3 (VLAN IP, static routes, default gateway). Every field is validated, commands are built on the server per dialect, runs are dry run first, back up the config, save it, and are logged. The command syntax is written from vendor documentation and has **not been verified on real hardware** - read each dry run. There is no automatic rollback: port, VLAN, route or address changes can cut your connection to the switch, so restore from the pre-change backup if that happens.
