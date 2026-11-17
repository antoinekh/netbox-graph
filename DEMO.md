# Demo scenarios

All outputs below are real. They come from NetBox 4.7.5 with the `netbox-demo-v4.7.sql` demo data and the objects that `manage.py seed_blast_radius_demo` adds (see [the README](README.md#demo-data)). Run the commands from `/home/antoine/tools/perso/netbox/netbox/netbox` with `../venv/bin/python manage.py ...`. The URLs assume NetBox on `http://localhost:8000`, logged in as `admin`.

Two questions, two answers:

- **Change impact**: "if I change A, which other assets are impacted?" Everything that depends on A, transitively, whatever the redundancy. This is the main question of the plugin: Impact tab, Dependency explorer, `blast_radius <object>`.
- **Failure simulation**: "if A goes down, what loses service?" Only what loses every path to a root, with redundancy taken into account: What if page, `blast_radius --failure <object>`.

## 1. A core switch: exposed to the change, protected from the failure

`ncsu-coreswitch1` is one of the two core switches of the NC State campus. Each building switch has two uplinks to each core switch, through patch panels and one dark fiber per building.

- Impact tab: <http://localhost:8000/dcim/devices/96/impact/>
- Failure: <http://localhost:8000/plugins/blast-radius/what-if/?devices=96>

```text
$ manage.py blast_radius ncsu-coreswitch1
Change on device ncsu-coreswitch1

Impacted by the change (12)
  Devices (9)
    1  PP:B117
    1  PP:B118
    1  PP:B128
    3  PP:MDF   via PP:B117 > 350927
    3  PP:MDF   via PP:B118 > 398282
    3  PP:MDF   via PP:B128 > 319031
    4  ncsu117-distswitch1   via PP:B117 > 350927 > PP:MDF
    4  ncsu118-distswitch1   via PP:B118 > 398282 > PP:MDF
    4  ncsu128-distswitch1   via PP:B128 > 319031 > PP:MDF
  Circuits (3)
    2  319031   via PP:B128
    2  350927   via PP:B117
    2  398282   via PP:B118

Depends on (4)
  Power panels (2)
    2  Panel 1   via P1-3A
    2  Panel 2   via P2-3B
  Power feeds (2)
    1  P1-3A
    1  P2-3B

Contacts to notify (1)
  NCSU Network Operations: Operational contact of circuit 319031; Operational contact of circuit 350927; Operational contact of circuit 398282; Operational contact of device ncsu-coreswitch1
```

```text
$ manage.py blast_radius --failure ncsu-coreswitch1
Failed: ncsu-coreswitch1

Context
  contacts (1)
    notify   NCSU Network Operations: Operational contact of device ncsu-coreswitch1
```

A change on the core switch touches the three buildings, so the CAB must know about them. A failure of the same switch breaks nothing: every building keeps its uplinks to `ncsu-coreswitch2`.

## 2. One uplink of a dual-homed switch fails: no impact

Cable #124 connects `ncsu128-distswitch1` `xe-0/0/0` to its patch panel. The switch has three more uplinks.

- Failure: <http://localhost:8000/plugins/blast-radius/what-if/?cables=124>

```text
$ manage.py blast_radius --failure cable:124
Failed: Cable #124
No impact: every other object keeps a path to a root.
```

## 3. The VPN hub router

`dmi01-scranton-rtr01` is the hub of the `DMVPN-DM` tunnel. The 12 other branch routers are spokes.

- Impact tab: <http://localhost:8000/dcim/devices/9/impact/>
- Failure: <http://localhost:8000/plugins/blast-radius/what-if/?devices=9>

Change impact, limited to 2 hops (the full answer has 47 assets, VMs and IPs included):

```text
$ manage.py blast_radius --hops 2 dmi01-scranton-rtr01
Change on device dmi01-scranton-rtr01

Impacted by the change (21)
  Devices (3)
    1  dmi01-scranton-sw01
    2  dmi01-scranton-esx01   via dmi01-scranton-sw01
    2  dmi01-scranton-esx02   via dmi01-scranton-sw01
  Interfaces (13)
    2  dmi01-akron-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-albany-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-binghamton-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-buffalo-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-camden-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-nashua-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-pittsfield-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-rochester-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-scranton-sw01 GigabitEthernet1/0/1   via dmi01-scranton-sw01
    2  dmi01-stamford-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-syracuse-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-utica-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
    2  dmi01-yonkers-rtr01 Tunnel0   via dmi01-scranton-rtr01 Tunnel0
  Circuits (1)
    1  DOQHD947
  Tunnels (1)
    2  DMVPN-DM   via dmi01-scranton-rtr01 Tunnel0
  VLANs (1)
    2  Voice (200)   via dmi01-scranton-rtr01 GigabitEthernet0/1/0
  IP addresses (2)
    2  10.255.0.1/24   via dmi01-scranton-rtr01 Tunnel0
    2  203.0.113.9/24   via dmi01-scranton-rtr01 GigabitEthernet0/0/1

Depends on (5)
  Devices (1)
    1  dmi01-scranton-pdu01
  Circuits (2)
    1  1002844901
    1  DOQHD947
  Provider networks (1)
    2  Level3 MPLS   via DOQHD947
  Power feeds (1)
    2  Scranton Feed A   via dmi01-scranton-pdu01

Contacts to notify (4)
  Dwight Schrute: Operational contact of device dmi01-scranton-rtr01; Operational contact of site DM-Scranton
  Level 3 NOC: Operational contact of circuit DOQHD947
  Michael Scott: Administrative contact of site DM-Scranton; Administrative contact of tunnel DMVPN-DM
  Pamela Halpert: Administrative contact of site DM-Scranton
```

Failure:

```text
$ manage.py blast_radius --failure dmi01-scranton-rtr01
Failed: dmi01-scranton-rtr01

Physical
  Devices (3)
    down     dmi01-scranton-esx01 [DM-Scranton]: isolated: no path left to a root
    down     dmi01-scranton-esx02 [DM-Scranton]: isolated: no path left to a root
    down     dmi01-scranton-sw01 [DM-Scranton]: isolated: no path left to a root
  Circuits (2)
    degraded 1002844901 [DM-Scranton]: device dmi01-scranton-rtr01 at one end is down
    degraded DOQHD947 [DM-Scranton]: device dmi01-scranton-rtr01 at one end is down

Virtualization
  Clusters (1)
    down     DM-Scranton-vSphere [DM-Scranton]: every host is down
  Virtual machines (4)
    down     dm-erp01 [DM-Scranton]: pinned to host dmi01-scranton-esx01, which is down
    down     dm-files01 [DM-Scranton]: cluster DM-Scranton-vSphere is down
    down     dm-mail01 [DM-Scranton]: cluster DM-Scranton-vSphere is down
    down     dm-voip01 [DM-Scranton]: cluster DM-Scranton-vSphere is down

Services
  Tunnels (1)
    down     DMVPN-DM: hub dmi01-scranton-rtr01 Tunnel0 is down: all 12 spokes cut off
  L2VPNs (1)
    degraded DM-Voice (200): 1 of 3 terminations lost: Voice (200) at DM-Scranton
  VLANs (1)
    down     Voice (200) [DM-Scranton]: every interface carrying it is down
  IP addresses (6)
    down     10.112.161.10/24: interface dm-erp01 eth0 is down
    down     10.112.161.11/24: interface dm-mail01 eth0 is down
    down     10.112.161.12/24: interface dm-files01 eth0 is down
    down     10.112.162.10/24: interface dm-voip01 eth0 is down
    down     10.255.0.1/24: interface dmi01-scranton-rtr01 Tunnel0 is down
    down     203.0.113.9/24: interface dmi01-scranton-rtr01 GigabitEthernet0/0/1 is down

Context
  Contacts (4)
    notify   Dwight Schrute: Operational contact of device dmi01-scranton-rtr01; Operational contact of site DM-Scranton
    notify   Level 3 NOC: Operational contact of circuit DOQHD947
    notify   Michael Scott: Administrative contact of site DM-Scranton; Administrative contact of tunnel DMVPN-DM
    notify   Pamela Halpert: Administrative contact of cluster DM-Scranton-vSphere; Administrative contact of site DM-Scranton
```

The tunnel rules are visible in both answers: a hub reaches every spoke; a spoke reaches only the tunnel. Compare with a spoke, `dmi01-akron-rtr01`: its failure leaves `DMVPN-DM` degraded, `1 of 12 spokes down`.

## 4. A power feed, then two power panels

The Scranton comms closet has one utility feed for its PDU, which powers the router, the switch and both ESXi hosts.

- Impact tab: <http://localhost:8000/dcim/power-feeds/51/impact/>
- Failure: <http://localhost:8000/plugins/blast-radius/what-if/?power_feeds=51>

```text
$ manage.py blast_radius --failure feed:"Scranton Feed A"
Failed: Scranton Feed A

Physical
  Devices (5)
    down     dmi01-scranton-esx01 [DM-Scranton]: no power (fed by dmi01-scranton-pdu01)
    down     dmi01-scranton-esx02 [DM-Scranton]: no power (fed by dmi01-scranton-pdu01)
    down     dmi01-scranton-pdu01 [DM-Scranton]: no power (fed by Scranton Feed A)
    down     dmi01-scranton-rtr01 [DM-Scranton]: no power (fed by dmi01-scranton-pdu01)
    down     dmi01-scranton-sw01 [DM-Scranton]: no power (fed by dmi01-scranton-pdu01)
  Circuits (2)
    degraded 1002844901 [DM-Scranton]: device dmi01-scranton-rtr01 at one end is down
    degraded DOQHD947 [DM-Scranton]: device dmi01-scranton-rtr01 at one end is down

Virtualization
  Clusters (1)
    down     DM-Scranton-vSphere [DM-Scranton]: every host is down
  Virtual machines (4)
    down     dm-erp01 [DM-Scranton]: pinned to host dmi01-scranton-esx01, which is down
    down     dm-files01 [DM-Scranton]: cluster DM-Scranton-vSphere is down
    down     dm-mail01 [DM-Scranton]: cluster DM-Scranton-vSphere is down
    down     dm-voip01 [DM-Scranton]: cluster DM-Scranton-vSphere is down

Services
  Tunnels (1)
    down     DMVPN-DM: hub dmi01-scranton-rtr01 Tunnel0 is down: all 12 spokes cut off
  (VLAN, L2VPN, IP addresses and contacts as in scenario 3)
```

The change impact of the same feed lists 52 assets (5 devices, 16 interfaces, the MPLS circuit, the cluster, 4 VMs and their interfaces, the tunnel, the L2VPN, the VLAN and 18 IP addresses).

On the campus, each core switch has an A feed from `Panel 1` and a B feed from `Panel 2`:

```text
$ manage.py blast_radius --failure panel:"Panel 1"
Failed: Panel 1

Power
  Power feeds (16)
    down     P1-10A [MDF]: no power (fed by Panel 1)
    ... (the 16 feeds of Panel 1, nothing else)
```

```text
$ manage.py blast_radius --failure panel:"Panel 1" panel:"Panel 2"
Failed: Panel 1, Panel 2

Physical
  Devices (11)
    down     PP:B117 [MDF]: isolated: no path left to a root
    down     PP:B118 [MDF]: isolated: no path left to a root
    down     PP:B128 [MDF]: isolated: no path left to a root
    down     PP:MDF [Butler Communications]: isolated: no path left to a root
    down     PP:MDF [D. S. Weaver Labs]: isolated: no path left to a root
    down     PP:MDF [Grinnells Lab]: isolated: no path left to a root
    down     ncsu-coreswitch1 [MDF]: no power (fed by P1-3A, P2-3B)
    down     ncsu-coreswitch2 [MDF]: no power (fed by P1-4A, P2-4B)
    down     ncsu117-distswitch1 [D. S. Weaver Labs]: isolated: no path left to a root
    down     ncsu118-distswitch1 [Grinnells Lab]: isolated: no path left to a root
    down     ncsu128-distswitch1 [Butler Communications]: isolated: no path left to a root
  Circuits (3)
    down     319031 [Butler Communications, MDF]: isolated: no path left to a root
    down     350927 [D. S. Weaver Labs, MDF]: isolated: no path left to a root
    down     398282 [Grinnells Lab, MDF]: isolated: no path left to a root
  ... (32 power feeds, contact NCSU Network Operations)
```

## 5. Circuits: one site isolated, one site saved by its second circuit

The Butler Communications building reaches the MDF through a single dark fiber, `319031`.

- Failure: <http://localhost:8000/plugins/blast-radius/what-if/?circuits=30>

```text
$ manage.py blast_radius --failure circuit:319031
Failed: 319031

Physical
  Devices (2)
    down     PP:MDF [Butler Communications]: isolated: no path left to a root
    down     ncsu128-distswitch1 [Butler Communications]: isolated: no path left to a root

Context
  Contacts (1)
    notify   NCSU Network Operations: Operational contact of circuit 319031
```

Each Dunder-Mifflin branch has an MPLS circuit and an Internet circuit. Losing the MPLS circuit of Akron changes nothing, because the Internet circuit is a root too:

```text
$ manage.py blast_radius --failure circuit:KKDG4923
Failed: KKDG4923

Context
  Contacts (1)
    notify   Level 3 NOC: Operational contact of circuit KKDG4923
```

Losing both circuits isolates the site (What if page: <http://localhost:8000/plugins/blast-radius/what-if/?circuits=1&circuits=19>):

```text
$ manage.py blast_radius --failure circuit:KKDG4923 circuit:1002840283
Failed: KKDG4923, 1002840283

Physical
  Devices (2)
    down     dmi01-akron-rtr01 [DM-Akron]: isolated: no path left to a root
    down     dmi01-akron-sw01 [DM-Akron]: isolated: no path left to a root

Services
  Tunnels (1)
    degraded DMVPN-DM: 1 of 12 spokes down: dmi01-akron-rtr01 Tunnel0
  IP addresses (2)
    down     10.255.0.11/24: interface dmi01-akron-rtr01 Tunnel0 is down
    down     203.0.113.1/24: interface dmi01-akron-rtr01 GigabitEthernet0/0/1 is down

Context
  Contacts (2)
    notify   Level 3 NOC: Operational contact of circuit KKDG4923
    notify   Michael Scott: Administrative contact of tunnel DMVPN-DM
```

## 6. Direct relations of a device: the four storage patterns

- Dependencies tab: <http://localhost:8000/dcim/devices/9/dependencies/>

```text
$ manage.py blast_radius --relations dmi01-scranton-rtr01
Relations of device dmi01-scranton-rtr01

Impact (26)
  generic relation IP address                   IP address: 10.255.0.1/24 (via Tunnel0)
  generic relation IP address                   IP address: 203.0.113.9/24 (via GigabitEthernet0/0/1)
  generic relation cable termination            cable: #29 (via GigabitEthernet0/0/1)
  generic relation cable termination            cable: #3 (via GigabitEthernet0/0/0)
  generic relation cable termination            cable: #51 (via GigabitEthernet0/1/0)
  generic relation cable termination            cable: #52 (via GigabitEthernet0/1/1)
  generic relation cable termination            cable: #77 (via PSU0)
  generic relation tunnel termination           tunnel: DMVPN-DM (via Tunnel0)
  reverse field    consoleports                 console port: con 0
  reverse field    consoleports                 console port: usb
  reverse field    interfaces                   interface: Cellular0/2/0
  ... (15 interfaces)
  reverse field    powerports                   power port: PSU0

Context (20)
  custom field     wan_hub (points here)        device: dmi01-akron-rtr01
  ... (12 branch routers point to this hub through the object custom field wan_hub)
  forward field    device_type                  device type: ISR 1111-8P
  forward field    platform                     platform: Cisco IOS
  forward field    rack                         rack: Comms closet
  forward field    role                         device role: Router
  forward field    site                         site: DM-Scranton
  forward field    tenant                       tenant: Dunder-Mifflin, Inc.
  generic relation contact assignment           contact: Dwight Schrute
  generic relation journal entry                journal entry: 2026-11-17 20:30 (Warning)
```

The four patterns are there: forward fields (site, role, tenant), reverse fields (interfaces, power port), generic relations (IPs, cables and the tunnel termination found on the interfaces, the contact assignment and the journal entry on the device), and the object custom field `wan_hub`.

## 7. Single points of failure of a site

- Page: <http://localhost:8000/plugins/blast-radius/single-points-of-failure/?site=DM-Scranton>

```text
$ manage.py blast_radius --spof --site DM-Scranton
devices  VMs services  kind               site                               object
      5    4        2  power              DM-Scranton                        Scranton Feed A
      5    4        2  power              DM-Scranton                        Scranton Utility Panel
      4    4        2  power              DM-Scranton                        dmi01-scranton-pdu01
      3    4        2  articulation point DM-Scranton                        dmi01-scranton-rtr01
      2    4        0  articulation point DM-Scranton                        dmi01-scranton-sw01
      1    1        0  single cable       DM-Scranton                        Cable #147
      1    0        0  single cable       DM-Scranton                        Cable #149
```

Cable #147 connects `dmi01-scranton-esx01`. It isolates one host and one VM: `dm-erp01` is pinned to that host, the other VMs move to `esx02`.

## 8. Dependency explorer: everything of a type behind an object, and the paths between two objects

The explorer follows Infrahub Graph Traversal: Dependencies mode lists every object of the target types that an object reaches, each with its path; Path mode lists the paths between two objects. Select a result row to highlight its path in the graph.

Dependencies mode, the virtual machines behind a power feed:

- UI: <http://localhost:8000/plugins/blast-radius/explorer/?mode=dependencies&source=dcim.powerfeed:51&target_types=virtualization.virtualmachine&max_depth=6>

```text
$ curl -s -H "Authorization: Bearer nbt_<key>.<token>" "http://localhost:8000/api/plugins/blast-radius/dependencies/?source=dcim.powerfeed:51&types=virtualization.virtualmachine&max_depth=6"
{
  "count": 4,
  "truncated": false,
  "results": [
    {
      "name": "dm-erp01",
      "depth": 3,
      "path": ["power feed: dmi01-scranton-pdu01", "power outlet: dmi01-scranton-esx01", "virtual machine: dm-erp01"]
    },
    {
      "name": "dm-files01",
      "depth": 4,
      "path": ["power feed: dmi01-scranton-pdu01", "power outlet: dmi01-scranton-esx01", "cluster: DM-Scranton-vSphere", "virtual machine: dm-files01"]
    },
    ...
  ]
}
```

(Response shortened to the name, depth and path of each result.)

Path mode, two building switches: neither depends on the other, and the shortest links go through either core switch.

- UI: <http://localhost:8000/plugins/blast-radius/explorer/?mode=path&source=dcim.device:94&destination=dcim.device:93>

```text
$ manage.py blast_radius --path ncsu117-distswitch1 ncsu128-distswitch1
Neither object depends on the other; they are linked by 2 path(s):

  path 1, 8 hops: ncsu117-distswitch1
    -> cable (xe-0/0/3 - Port 4): PP:MDF
    -> cable (Rear Splice - term Z): 350927
    -> cable (term A - Rear Splice): PP:B117
    -> cable (Port 2 - xe-0/0/1): ncsu-coreswitch1
    -> cable (Port 2 - xe-0/0/5): PP:B128
    -> cable (term A - Rear Splice): 319031
    -> cable (Rear Splice - term Z): PP:MDF
    -> cable (xe-0/0/3 - Port 4): ncsu128-distswitch1

  path 2, 8 hops: ncsu117-distswitch1
    -> cable (xe-0/0/3 - Port 4): PP:MDF
    -> cable (Rear Splice - term Z): 350927
    -> cable (term A - Rear Splice): PP:B117
    -> cable (Port 4 - xe-0/0/1): ncsu-coreswitch2
    -> cable (Port 4 - xe-0/0/5): PP:B128
    -> cable (term A - Rear Splice): 319031
    -> cable (Rear Splice - term Z): PP:MDF
    -> cable (xe-0/0/3 - Port 4): ncsu128-distswitch1
```

Path mode, a power feed and a VM: the VM depends on the feed through both hosts of its cluster.

- UI: <http://localhost:8000/plugins/blast-radius/explorer/?mode=path&source=dcim.powerfeed:51&destination=virtualization.virtualmachine:546>

```text
$ manage.py blast_radius --path feed:"Scranton Feed A" vm:dm-mail01
dm-mail01 depends on Scranton Feed A (2 path(s)):

  path 1, 4 hops: Scranton Feed A
    -> power feed (Scranton Feed A - Input): dmi01-scranton-pdu01
    -> power outlet (Outlet 3 - PSU0): dmi01-scranton-esx01
    -> cluster: DM-Scranton-vSphere
    -> virtual machine: dm-mail01

  path 2, 4 hops: Scranton Feed A
    -> power feed (Scranton Feed A - Input): dmi01-scranton-pdu01
    -> power outlet (Outlet 4 - PSU0): dmi01-scranton-esx02
    -> cluster: DM-Scranton-vSphere
    -> virtual machine: dm-mail01
```

## Limits and next steps

- **The model decides the answer.** A dependency that NetBox does not hold does not exist for the plugin: routing (BGP sessions, IGP adjacencies), underlay paths of an overlay, application dependencies between VMs. The DMVPN tunnel rides on the Internet circuits, but nothing in NetBox says so; the plugin only knows that a tunnel termination sits on a router interface.
- **Data quality.** Cable paths must be complete and traced (`manage.py trace_paths`). An uncabled device has no physical dependency, and a power port without a cable is assumed always powered. The demo data needed `seed_blast_radius_demo` because tunnels, L2VPNs, power cabling, cluster hosts and object custom fields were empty.
- **Roots are a design choice.** They come from `PLUGINS_CONFIG`: core switch roles, provider networks, Internet circuit types. A wrong root gives wrong orientations and wrong failures.
- **Exposure is not outage.** Change impact lists every dependent asset; whether it breaks depends on redundancy (failure simulation) and on things the plugin cannot see (protocol timers, application failover).
- **Interfaces only exist when a service uses them.** The physical layer is drawn between devices, circuits and provider networks; an interface becomes a node only when an IP, a tunnel, an L2VPN or a VLAN uses it.
- **Scale.** The graph is rebuilt on each request: 0.3 s for this demo (450 nodes). For tens of thousands of devices, cache the graph and refresh it on change events (`EVENTS_PIPELINE`), or move it to a graph database: Apache AGE keeps PostgreSQL and adds Cypher, which pays off when the traversals become queries that users write, with depths and filters, or when the graph must be versioned per NetBox branch.
- **Next steps:** cache the graph per request cycle; time and branch awareness with `netbox-branching` (impact of a planned change before the merge, like Infrahub); event rule or check that blocks a change request touching a single point of failure; FHRP groups, LAGs and virtual chassis as redundancy; routing relationships as custom objects.
