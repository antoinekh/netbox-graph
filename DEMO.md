# Demo scenarios

All outputs below are real. They come from NetBox 4.7.5 with the `netbox-demo-v4.7.sql` demo data and the objects that `manage.py seed_netbox_graph_demo` adds (see [the demo data](docs/development.md#demo-data)). Run the commands from the NetBox source directory with `manage.py ...`. The URLs assume NetBox on `http://localhost:8000`.

- **Change impact**: "if I change A, which other assets are impacted?" Everything that depends on A, whatever the redundancy.
- **Failure simulation**: "if A goes down, what loses service?" Only what loses every path to a root, with redundancy taken into account.

## 1. A core switch: exposed to the change, protected from the failure

`ncsu-coreswitch1` is one of the two core switches of the NC State campus. Each building switch has two uplinks to each core switch, through patch panels and one dark fiber per building.

- Impact tab: <http://localhost:8000/dcim/devices/96/impact/>
- Failure: <http://localhost:8000/plugins/graph/what-if/?objects=dcim.device:96>

```text
$ manage.py netbox_graph ncsu-coreswitch1
Change on device ncsu-coreswitch1

Impacted by the change (18)
  Devices (9)
    1  PP:B117
    ...
    4  ncsu117-distswitch1   via PP:B117 > 350927 > PP:MDF
    4  ncsu118-distswitch1   via PP:B118 > 398282 > PP:MDF
    4  ncsu128-distswitch1   via PP:B128 > 319031 > PP:MDF
  Circuits (3)
  Circuit terminations (6)
  ...
```

```text
$ manage.py netbox_graph --failure ncsu-coreswitch1
Failed: ncsu-coreswitch1

Context
  contacts (1)
    notify   NCSU Network Operations: Operational contact of device ncsu-coreswitch1
```

A change on the core switch touches the three buildings, so the CAB must know about them. A failure of the same switch breaks nothing: every building keeps its uplinks to `ncsu-coreswitch2`.

## 2. A power feed

The Scranton comms closet has one utility feed for its PDU, which powers the router, the switch and both ESXi hosts.

- Impact tab: <http://localhost:8000/dcim/power-feeds/51/impact/>
- Failure: <http://localhost:8000/plugins/graph/what-if/?objects=dcim.powerfeed:51>

```text
$ manage.py netbox_graph --failure feed:"Scranton Feed A"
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
  ...
```

The change impact of the same feed lists 116 assets: the 5 Scranton devices and, through the hub router, the 12 branch routers and their switches (29 devices), 13 circuits, the cluster and 4 VMs, 2 tunnels, the L2VPN, 3 VLANs, 32 IP addresses, 2 applications, 26 circuit terminations and 3 prefixes.

## 3. Paths between two objects

Path mode, two building switches: neither depends on the other, and the shortest links go through either core switch.

- UI: <http://localhost:8000/plugins/graph/explorer/?mode=path&source=dcim.device:94&destination=dcim.device:93>

```text
$ manage.py netbox_graph --path ncsu117-distswitch1 ncsu128-distswitch1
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

## 4. Every relation counts: generic keys, custom fields, custom objects

The references layer follows every stored link of every model. The seed adds two applications as custom objects (plugin `netbox-custom-objects`), with one field of each kind: `site` (object), `servers` (multi-object), `frontend` (polymorphic object) and `backends` (polymorphic multi-object).

A site: its prefixes point to it through the generic key `scope`, the applications through their `site` field:

- Impact tab: <http://localhost:8000/dcim/sites/10/impact/?target_types=ipam.prefix&target_types=netbox_custom_objects.table3model&max_depth=1>

```text
$ manage.py netbox_graph site:DM-Scranton --types prefix,application --max-depth 1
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

- Explorer: <http://localhost:8000/plugins/graph/explorer/?mode=dependencies&source=netbox_custom_objects.table3model:1&direction=upstream>

```text
$ manage.py netbox_graph application:ERP --max-depth 1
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
    1  netbox-graph-demo

Contacts to notify (0)
```

Without a depth limit, the application depends on 51 objects: the curated layers add the cluster, both ESXi hosts, the switch, the router, the PDU, the feed and the panel, the circuits and the MPLS cloud; the references add the device types, roles, manufacturers, providers, regions, tenants and tags along the way.

## Limits

Read [the limits of this PoC](docs/limits.md) before you trust an answer.
