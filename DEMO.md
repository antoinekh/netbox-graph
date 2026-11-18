# Demo scenarios

All outputs below are real. They come from NetBox 4.7.5 with the `netbox-demo-v4.7.sql` demo data and the objects that `manage.py seed_graph_explorer_demo` adds (see [the demo data](docs/development.md#demo-data)). Run the commands from `/home/antoine/tools/perso/netbox/netbox/netbox` with `../venv/bin/python manage.py ...`. The URLs assume NetBox on `http://localhost:8000`, logged in as `admin`.

Two questions, two answers:

- **Change impact**: "if I change A, which other assets are impacted?" Everything that depends on A, transitively, whatever the redundancy. This is the main question of the plugin: Impact tab, Dependency explorer, `graph_explorer <object>`.
- **Failure simulation**: "if A goes down, what loses service?" Only what loses every path to a root, with redundancy taken into account: What if page, `graph_explorer --failure <object>`.

## 1. A core switch: exposed to the change, protected from the failure

`ncsu-coreswitch1` is one of the two core switches of the NC State campus. Each building switch has two uplinks to each core switch, through patch panels and one dark fiber per building.

- Impact tab: <http://localhost:8000/dcim/devices/96/impact/>
- Failure: <http://localhost:8000/plugins/graph-explorer/what-if/?objects=dcim.device:96>

```text
$ manage.py graph_explorer ncsu-coreswitch1
Change on device ncsu-coreswitch1

Impacted by the change (18)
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
  Circuit terminations (6)
    3  319031: Termination A   via PP:B128 > 319031
    3  319031: Termination Z   via PP:B128 > 319031
    3  350927: Termination A   via PP:B117 > 350927
    3  350927: Termination Z   via PP:B117 > 350927
    3  398282: Termination A   via PP:B118 > 398282
    3  398282: Termination Z   via PP:B118 > 398282

Depends on (22)
  Power panels (2)
    2  Panel 1   via P1-3A
    2  Panel 2   via P2-3B
  Power feeds (2)
    1  P1-3A
    1  P2-3B
  Cables (2)
    2  #142   via P1-3A
    2  #143   via P2-3B
  Device roles (1)
    1  Core Switch
  Device types (1)
    1  EX9214
  ... (location, manufacturer, rack and rack role, 3 regions, site, 4 tags, tenant and tenant group)

Contacts to notify (1)
  NCSU Network Operations: Operational contact of circuit 319031; Operational contact of circuit 350927; Operational contact of circuit 398282; Operational contact of device ncsu-coreswitch1
```

```text
$ manage.py graph_explorer --failure ncsu-coreswitch1
Failed: ncsu-coreswitch1

Context
  contacts (1)
    notify   NCSU Network Operations: Operational contact of device ncsu-coreswitch1
```

A change on the core switch touches the three buildings, so the CAB must know about them. A failure of the same switch breaks nothing: every building keeps its uplinks to `ncsu-coreswitch2`.

The circuit terminations and most of the "depends on" list come from the references layer: a termination depends on its circuit, the switch on its device type, role, site, tenant and tags. The 2 modules of the switch are part of it, so they are not listed. The failure simulation does not use the references layer, so its answer stays the same.

## 2. One uplink of a dual-homed switch fails: no impact

Cable #124 connects `ncsu128-distswitch1` `xe-0/0/0` to its patch panel. The switch has three more uplinks.

- Failure: <http://localhost:8000/plugins/graph-explorer/what-if/?objects=dcim.cable:124>

```text
$ manage.py graph_explorer --failure cable:124
Failed: Cable #124
No impact: every other object keeps a path to a root.
```

## 3. The VPN hub router

`dmi01-scranton-rtr01` is the hub of the `DMVPN-DM` tunnel. The 12 other branch routers are spokes.

- Impact tab: <http://localhost:8000/dcim/devices/9/impact/>
- Failure: <http://localhost:8000/plugins/graph-explorer/what-if/?objects=dcim.device:9>

Change impact, limited to 1 hop (the full answer has 114 assets: 27 devices, 13 circuits, the cluster and 4 VMs, 2 tunnels, the L2VPN, 3 VLANs, 2 applications, 32 IP addresses...):

```text
$ manage.py graph_explorer --hops 1 dmi01-scranton-rtr01
Change on device dmi01-scranton-rtr01

Impacted by the change (15)
  Devices (13)
    1  dmi01-akron-rtr01
    1  dmi01-albany-rtr01
    1  dmi01-binghamton-rtr01
    1  dmi01-buffalo-rtr01
    1  dmi01-camden-rtr01
    1  dmi01-nashua-rtr01
    1  dmi01-pittsfield-rtr01
    1  dmi01-rochester-rtr01
    1  dmi01-scranton-sw01
    1  dmi01-stamford-rtr01
    1  dmi01-syracuse-rtr01
    1  dmi01-utica-rtr01
    1  dmi01-yonkers-rtr01
  Circuits (1)
    1  DOQHD947
  Applications (1)
    1  Voice

Depends on (9)
  Devices (1)
    1  dmi01-scranton-pdu01
  Circuits (2)
    1  1002844901
    1  DOQHD947
  Device roles (1)
    1  Router
  Device types (1)
    1  ISR 1111-8P
  Platforms (1)
    1  Cisco IOS
  Racks (1)
    1  Comms closet
  Sites (1)
    1  DM-Scranton
  Tenants (1)
    1  Dunder-Mifflin, Inc.

Contacts to notify (4)
  Dwight Schrute: Operational contact of device dmi01-scranton-rtr01; Operational contact of site DM-Scranton
  Level 3 NOC: Operational contact of circuit DOQHD947
  Michael Scott: Administrative contact of site DM-Scranton
  Pamela Halpert: Administrative contact of site DM-Scranton
```

The 12 branch routers are at hop 1 because each one names the hub in its `wan_hub` object custom field: the references layer reads that as "the branch router depends on the hub". The `Voice` application is a custom object whose polymorphic `frontend` field points to the router. With `--layers physical,power,virtualization,services --hops 2`, only the curated answer is left (20 assets): the switch and both ESXi hosts, the MPLS circuit, the tunnel and the 12 spoke tunnel interfaces, the voice VLAN and 2 IP addresses.

Failure:

```text
$ manage.py graph_explorer --failure dmi01-scranton-rtr01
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
- Failure: <http://localhost:8000/plugins/graph-explorer/what-if/?objects=dcim.powerfeed:51>

```text
$ manage.py graph_explorer --failure feed:"Scranton Feed A"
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

The change impact of the same feed lists 116 assets: the 5 Scranton devices and, through the hub router, the 12 branch routers and their switches (29 devices), 13 circuits, the cluster and 4 VMs, 2 tunnels, the L2VPN, 3 VLANs, 32 IP addresses, 2 applications, 26 circuit terminations and 3 prefixes.

On the campus, each core switch has an A feed from `Panel 1` and a B feed from `Panel 2`:

```text
$ manage.py graph_explorer --failure panel:"Panel 1"
Failed: Panel 1

Power
  Power feeds (16)
    down     P1-10A [MDF]: no power (fed by Panel 1)
    ... (the 16 feeds of Panel 1, nothing else)
```

```text
$ manage.py graph_explorer --failure panel:"Panel 1" panel:"Panel 2"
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

- Failure: <http://localhost:8000/plugins/graph-explorer/what-if/?objects=circuits.circuit:30>

```text
$ manage.py graph_explorer --failure circuit:319031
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
$ manage.py graph_explorer --failure circuit:KKDG4923
Failed: KKDG4923

Context
  Contacts (1)
    notify   Level 3 NOC: Operational contact of circuit KKDG4923
```

Losing both circuits isolates the site (What if page: <http://localhost:8000/plugins/graph-explorer/what-if/?objects=circuits.circuit:1&objects=circuits.circuit:19>):

```text
$ manage.py graph_explorer --failure circuit:KKDG4923 circuit:1002840283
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
$ manage.py graph_explorer --relations dmi01-scranton-rtr01
Relations of device dmi01-scranton-rtr01

Impact (26)
  generic relation IP address (assigned_object) IP address: 10.255.0.1/24 (via Tunnel0)
  generic relation IP address (assigned_object) IP address: 203.0.113.9/24 (via GigabitEthernet0/0/1)
  generic relation cable termination (termination) cable: #29 (via GigabitEthernet0/0/1)
  generic relation cable termination (termination) cable: #3 (via GigabitEthernet0/0/0)
  generic relation cable termination (termination) cable: #51 (via GigabitEthernet0/1/0)
  generic relation cable termination (termination) cable: #52 (via GigabitEthernet0/1/1)
  generic relation cable termination (termination) cable: #77 (via PSU0)
  generic relation tunnel termination (termination) tunnel: DMVPN-DM (via Tunnel0)
  reverse field    console port (device)        console port: con 0
  reverse field    console port (device)        console port: usb
  reverse field    interface (device)           interface: Cellular0/2/0
  ... (15 interfaces)
  reverse field    power port (device)          power port: PSU0

Context (21)
  custom field     device (wan_hub)             device: dmi01-akron-rtr01
  ... (12 branch routers point to this hub through the object custom field wan_hub)
  forward field    device_type                  device type: ISR 1111-8P
  forward field    platform                     platform: Cisco IOS
  forward field    rack                         rack: Comms closet
  forward field    role                         device role: Router
  forward field    site                         site: DM-Scranton
  forward field    tenant                       tenant: Dunder-Mifflin, Inc.
  generic relation Application (frontend)       Application: Voice
  generic relation contact assignment (object)  contact: Dwight Schrute
  generic relation journal entry (assigned_object) journal entry: 2026-11-17 20:30 (Warning)
```

The four patterns are there: forward fields (site, role, tenant), reverse fields (interfaces, power port), generic relations (IPs, cables and the tunnel termination found on the interfaces, the contact assignment, the journal entry and the polymorphic `frontend` field of a custom object on the device), and the object custom field `wan_hub`. Each relation is named `<holder type> (<field>)`, so a relation of a custom object or of another plugin reads the same way as a core one.

## 7. Single points of failure of a site

- Page: <http://localhost:8000/plugins/graph-explorer/single-points-of-failure/?site=DM-Scranton> (the result of the last background run; start `manage.py rqworker` first)

```text
$ manage.py graph_explorer --spof --site DM-Scranton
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

- UI: <http://localhost:8000/plugins/graph-explorer/explorer/?mode=dependencies&source=dcim.powerfeed:51&target_types=virtualization.virtualmachine&max_depth=6>

```text
$ curl -s -H "Authorization: Bearer nbt_<key>.<token>" "http://localhost:8000/api/plugins/graph-explorer/dependencies/?source=dcim.powerfeed:51&types=virtualization.virtualmachine&max_depth=6"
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

- UI: <http://localhost:8000/plugins/graph-explorer/explorer/?mode=path&source=dcim.device:94&destination=dcim.device:93>

```text
$ manage.py graph_explorer --path ncsu117-distswitch1 ncsu128-distswitch1
Neither object depends on the other; they are linked by 2 path(s):

  path 1, 8 hops: ncsu117-distswitch1
    -> cable (xe-0/0/0 - Port 1): PP:MDF
    -> cable (Rear Splice - term Z): 350927
    -> cable (term A - Rear Splice): PP:B117
    -> cable (Port 1 - xe-0/0/0): ncsu-coreswitch1
    -> cable (Port 1 - xe-0/0/4): PP:B128
    -> cable (term A - Rear Splice): 319031
    -> cable (Rear Splice - term Z): PP:MDF
    -> cable (xe-0/0/0 - Port 1): ncsu128-distswitch1

  path 2, 8 hops: ncsu117-distswitch1
    -> cable (xe-0/0/0 - Port 1): PP:MDF
    -> cable (Rear Splice - term Z): 350927
    -> cable (term A - Rear Splice): PP:B117
    -> cable (Port 3 - xe-0/0/0): ncsu-coreswitch2
    -> cable (Port 3 - xe-0/0/4): PP:B128
    -> cable (term A - Rear Splice): 319031
    -> cable (Rear Splice - term Z): PP:MDF
    -> cable (xe-0/0/0 - Port 1): ncsu128-distswitch1
```

Each hop between two devices stands for several parallel cables; the label shows one of them. The curated links come first: the two switches also share their device type, role and tenant, so a 2-hop path through any of them exists, but the references are only tried when no curated path exists.

Path mode, a power feed and a VM: the VM depends on the feed through both hosts of its cluster.

- UI: <http://localhost:8000/plugins/graph-explorer/explorer/?mode=path&source=dcim.powerfeed:51&destination=virtualization.virtualmachine:546>

```text
$ manage.py graph_explorer --path feed:"Scranton Feed A" vm:dm-mail01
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

## 9. Every relation counts: generic keys, custom fields, custom objects

The references layer follows every stored link of every model. The seed adds two applications as custom objects (plugin `netbox-custom-objects`), with one field of each kind: `site` (object), `servers` (multi-object), `frontend` (polymorphic object) and `backends` (polymorphic multi-object).

A VM that an application lists in its polymorphic multi-object field:

```text
$ manage.py graph_explorer vm:dm-mail01 --types application
Change on virtual machine dm-mail01

Impacted by the change (1)
  Applications (1)
    1  ERP

Depends on (0)

Contacts to notify (0)
```

A site: its prefixes point to it through the generic key `scope`, the applications through their `site` field:

- Impact tab: <http://localhost:8000/dcim/sites/10/impact/?target_types=ipam.prefix&target_types=netbox_custom_objects.table3model&max_depth=1>

```text
$ manage.py graph_explorer site:DM-Scranton --types prefix,application --max-depth 1
Change on site DM-Scranton

Impacted by the change (7)
  Applications (2)
    1  ERP
    1  Voice
  Prefixes (5)
    1  10.112.160.0/22
    1  10.112.160.0/28
    1  10.112.161.0/24
    1  10.112.162.0/24
    1  10.112.163.0/24

Depends on (0)

Contacts to notify (3)
  Dwight Schrute: Operational contact of site DM-Scranton
  Michael Scott: Administrative contact of site DM-Scranton
  Pamela Halpert: Administrative contact of site DM-Scranton
```

What the ERP application depends on, one hop away: each field kind gives a direct dependency.

- Explorer: <http://localhost:8000/plugins/graph-explorer/explorer/?mode=dependencies&source=netbox_custom_objects.table3model:1&direction=upstream>

```text
$ manage.py graph_explorer application:ERP --max-depth 1
Change on Application ERP

Impacted by the change (0)

Depends on (6)
  Virtual machines (3)
    1  dm-erp01
    1  dm-files01
    1  dm-mail01
  IP addresses (1)
    1  10.112.161.12/24
  Sites (1)
    1  DM-Scranton
  Tags (1)
    1  graph-explorer-demo

Contacts to notify (0)
```

Without a depth limit, the application depends on 51 objects: the curated layers add the cluster, both ESXi hosts, the switch, the router, the PDU, the feed and the panel, the circuits and the MPLS cloud; the references add the device types, roles, manufacturers, providers, regions, tenants and tags along the way.

A shared object reaches every object that uses it. The max results filter keeps the answer short and says so:

```text
$ manage.py graph_explorer devicetype:isr1111 --types device --max-depth 1 --max-results 3
Change on device type ISR 1111-8P

Impacted by the change (3, limited to the max results)
  Devices (3)
    1  dmi01-akron-rtr01
    1  dmi01-albany-rtr01
    1  dmi01-binghamton-rtr01

Depends on (0)

Contacts to notify (0)
```

## Limits and next steps

- **The model decides the answer.** A dependency that NetBox does not hold does not exist for the plugin: routing (BGP sessions, IGP adjacencies), underlay paths of an overlay, application dependencies between VMs. The DMVPN tunnel rides on the Internet circuits, but nothing in NetBox says so; the plugin only knows that a tunnel termination sits on a router interface.
- **Data quality.** Cable paths must be complete and traced (`manage.py trace_paths`). An uncabled device has no physical dependency, and a power port without a cable is assumed always powered. The demo data needed `seed_graph_explorer_demo` because tunnels, L2VPNs, power cabling, cluster hosts and object custom fields were empty.
- **Roots are a design choice.** They come from `PLUGINS_CONFIG`: core switch roles, provider networks, Internet circuit types. A wrong root gives wrong orientations and wrong failures.
- **Exposure is not outage.** Change impact lists every dependent asset; whether it breaks depends on redundancy (failure simulation) and on things the plugin cannot see (protocol timers, application failover).
- **References have a fixed direction.** The holder depends on what it references. That is right for most fields and wrong for some (a virtual chassis and its master, a config context and its sites). A custom field like `wan_hub` becomes a dependency whether it means one or not.
- **Shared objects make long answers.** A change on a tag, a tenant or a device type reaches everything that uses it. Use the filters, or the `reference_excluded_models` setting.
- **Scale.** Each process builds the graph once (0.8 s for this demo, 6,936 nodes) and updates it from the change log; each web worker keeps its own copy. [At a larger scale](docs/performance.md#at-a-larger-scale) gives the numbers up to 100 times this demo and the next steps.
- **Next steps:** cache the graph per request cycle; time and branch awareness with `netbox-branching` (impact of a planned change before the merge, like Infrahub); event rule or check that blocks a change request touching a single point of failure; FHRP groups, LAGs and virtual chassis as redundancy; routing relationships as custom objects.
