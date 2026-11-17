# netbox-blast-radius

A proof-of-concept NetBox plugin that answers one question from the data already in NetBox: **if I change this asset, which other assets are impacted?** It also answers the questions around it: what does this asset depend on, how are two assets linked, what really breaks if it fails, and where are the single points of failure.

No table, no sync: the plugin reads NetBox and builds a graph in memory with [networkx](https://networkx.org/) on each request.

> [!NOTE]
> This is a proof of concept for NetBox 4.7. It is tested on the NetBox demo data plus a small seed of demo objects. [DEMO.md](DEMO.md) shows eight scenarios with their real output.

## Contents

- [What it answers](#what-it-answers)
- [Architecture](#architecture)
- [How it works](#how-it-works)
- [Change impact and failure are two different questions](#change-impact-and-failure-are-two-different-questions)
- [Close to Infrahub Graph Traversal](#close-to-infrahub-graph-traversal)
- [User interface](#user-interface)
- [REST API](#rest-api)
- [Command line](#command-line)
- [Configuration](#configuration)
- [Installation](#installation)
- [Demo data](#demo-data)
- [Tests](#tests)
- [Permissions](#permissions)
- [Limits](#limits)
- [Code layout](#code-layout)

## What it answers

| Question | Where | Example from the demo |
|----------|-------|-----------------------|
| If I change A, which assets are impacted? | Impact tab, Dependency explorer, `blast_radius A` | A change on `dmi01-scranton-rtr01` reaches its switch, two ESXi hosts, a cluster, 4 VMs, the DMVPN tunnel and its 12 spokes, a voice L2VPN and 18 IP addresses |
| What does A depend on? | Impact tab, Dependency explorer | `dm-erp01` depends on its cluster, both ESXi hosts, the switch, the router, two circuits, the MPLS cloud, the PDU, a feed and a panel |
| Which objects of type T sit behind A? | Dependency explorer, Dependencies mode | 4 virtual machines behind `Scranton Feed A` |
| How are A and B linked? | Dependency explorer, Path mode | `ncsu117-distswitch1` and `ncsu128-distswitch1`: 2 paths of 8 hops, one through each core switch |
| If A fails, what loses service? | What if page, `blast_radius --failure A` | `ncsu-coreswitch1` fails: nothing, the buildings keep the second core switch |
| Where are the single points of failure? | Single points of failure page | `Scranton Feed A`: 5 devices, 4 VMs, 2 services |
| What is A directly linked to? | Dependencies tab | Forward and reverse fields, generic relations, object custom fields, each classed impact or context |

## Architecture

![Architecture: NetBox data, graph builder, two analyses, UI, API and CLI](docs/architecture.drawio.svg)

- `graph.py` reads NetBox and builds one typed `networkx.MultiDiGraph` with five layers. Nodes carry the NetBox model, primary key, name, URL and site; edges carry the layer, the impact or context class, and the relation (the NetBox model that holds the link).
- `impact.py` turns it into a dependency graph and answers change impact, dependencies and paths.
- `simulation.py` answers failures: power, reachability of the roots, redundancy, and single points of failure.
- `relations.py` is independent of the graph: it lists the direct relations of any NetBox object.

The diagrams are draw.io SVG files: open them in draw.io to edit them.

## How it works

### The graph: five layers

| Layer | Nodes | Edges (supplier to dependent) | NetBox source |
|-------|-------|-------------------------------|---------------|
| Physical | devices, circuits, provider networks | one edge per cable or circuit hop, between the owners of the two ends | `CablePath.path` of every path that is not a power path; patch panels and circuit terminations stay on the path |
| Power | power panels, power feeds, PDUs, devices | panel to feed, feed or PDU to device | `PowerFeed.power_panel`, the `CablePath` of each `PowerPort` |
| Virtualization | clusters, virtual machines | host to cluster, cluster to VM, host to pinned VM | `Device.cluster`, `VirtualMachine.cluster`, `VirtualMachine.device` |
| Services | interfaces, IP addresses, tunnels, L2VPNs, VLANs | device to interface, interface to IP, tunnel, L2VPN, VLAN; VLAN to L2VPN | `IPAddress.assigned_object`, `TunnelTermination.termination`, `L2VPNTermination.assigned_object`, tagged and untagged VLANs of interfaces |
| Context | sites, contacts | site to device, contact to object | `Device.site`, `ContactAssignment.object` |

The context layer never propagates anything. It only tells whom to notify: the contacts of every impacted object, and the contacts of the sites of impacted devices.

### Roots and the direction of a cable

Power, virtualization and services edges have a natural direction. A cable has none. The plugin gives it one from the **roots**, the places that traffic must reach:

- devices whose role is in `root_roles` (default: `core-switch`),
- provider networks (`root_provider_networks`, default on): the MPLS cloud of the demo,
- circuits whose type is in `root_circuit_types` (default: `internet`): they lead to a network that NetBox does not model.

For each root, a breadth-first search measures the distance of every object, without crossing another root. On each cable, the end that is farther from a root depends on the end that is nearer. A branch router therefore depends on both of its upstream circuits, and nothing depends "back" through the MPLS cloud. A site that reaches no root at all uses its devices of the highest tier as roots (`role_tiers`), so it still has an answer.

![The dependency layers on the Scranton chain of the demo data](docs/dependency-layers.drawio.svg)

### Rules on top of the graph

- **Tunnels.** A change on a hub reaches every spoke. A change on a peer reaches the other peer. A change on a spoke reaches only the tunnel.
- **Interfaces of the source.** They are part of the source: they appear in the paths, not in the results.
- **VLANs.** A VLAN depends on the interfaces that carry it, and an L2VPN on its VLAN and interface terminations.
- **IP addresses** depend on their interface, so on its device or VM.

### Change impact

Change impact is a breadth-first search downstream in the dependency graph: every reachable asset, with its number of hops and the shortest path that explains it. "Depends on" is the same search upstream. A maximum depth (`--hops`, Max depth) stops the search early.

### Paths between two objects

Path mode first looks for a dependency path, in one direction then in the other. If there is none, it looks for any link without the context layer, then with it (a shared site or contact links almost everything, so it comes last). It lists the shortest paths first (`networkx.shortest_simple_paths`), up to the max paths and the max depth, either only the shortest ones or every path within the depth.

### Failure simulation

1. **Power.** A powered object goes dark when every one of its power inputs is gone: failed supplier or failed cable. A device with an A feed and a B feed survives one panel.
2. **Reachability.** The objects that reached a root before the failure and no longer reach one are isolated. Redundant uplinks keep a device up.
3. **Circuits.** A circuit whose device at one end is down is degraded.
4. **Virtualization.** A cluster is down when every host is down, degraded when some are. A VM is down when its pinned host or its cluster is down.
5. **Services.** An interface is down with its device; a VLAN when every interface that carries it is down; a tunnel when every hub, a peer, or every spoke is down (degraded when some spokes are); an L2VPN when fewer than two terminations remain.
6. **Contacts** of every failed or impacted object are listed with the reason to notify them.

The single points of failure are the articulation points of the cabling graph, the power objects, and the single cables on a bridge, each ranked by the devices, VMs and services its failure takes down.

### Direct relations: the four storage patterns

`discover_relations(obj)` works on any NetBox object, by introspection:

1. **Forward fields**: foreign keys, one-to-one and many-to-many fields, tags included, and generic foreign keys.
2. **Reverse fields**: `obj._meta.related_objects` (interfaces of a device, VMs of a cluster...).
3. **Generic relations stored as a content type and an id**: contact assignments, journal entries, image attachments, IP address assignments, cable terminations, tunnel terminations, L2VPN terminations, circuit terminations. For a device or a VM, the plugin also queries them on its components, so the IPs and cables of its interfaces show up with `via <interface>`.
4. **Object and multi-object custom fields**: objects whose custom field points to this object, and objects this object points to.

Each relation is classed **impact** or **context** by one readable mapping, `EDGE_CLASSES` in `relations.py`, keyed by the model on the other side of the relation. Change it to tune the classification.

## Change impact and failure are two different questions

![Change impact versus failure simulation on ncsu-coreswitch1](docs/change-vs-failure.drawio.svg)

Change impact lists **exposure**: every asset that depends on the changed one, whatever the redundancy. It answers the CAB question "who must know, what must we watch". Failure simulation lists **outage**: only what loses every path to a root, after power, redundancy and service rules. The same core switch has 12 impacted assets on a change and none on a failure.

## Close to Infrahub Graph Traversal

The Dependency explorer follows the two modes of Infrahub Graph Traversal (Infrahub 1.10 and later), on NetBox data:

| Infrahub Graph Traversal | netbox-blast-radius |
|--------------------------|---------------------|
| Dependencies mode: source object, target kinds, max depth, max results | Dependencies mode: source, target types, direction, max depth, max results |
| Each target with its path, select a result to highlight it | Each result with its path and relationship names, select a row to highlight it |
| Path mode: shortest paths only, or every path | Path mode: shortest paths only, or every path within the max depth, up to the max paths |
| `InfrahubReachableNodes` GraphQL query | `GET /api/plugins/blast-radius/dependencies/` |
| The schema decides which relationships to follow | The layers decide, and cables are oriented from the roots |
| Exposure, not impact | Change impact is exposure; failure simulation adds the redundancy rules that Infrahub leaves to custom checks |
| Branch and time on every edge | Not available: the graph is the current state of NetBox |

## User interface

| Page | URL | Content |
|------|-----|---------|
| Impact tab | `/<object>/impact/` on devices, interfaces, circuits, provider networks, power panels and feeds, clusters, VMs, VM interfaces, tunnels, L2VPNs, VLANs, IP addresses | Change impact with the dependency graph, impacted assets with their paths, what the object depends on, contacts to notify; buttons to simulate a failure and to open the explorer |
| Dependencies tab | `/<object>/dependencies/` on 14 models | Direct relations, impact and context columns, with the storage pattern of each |
| Dependency explorer | `/plugins/blast-radius/explorer/` | Dependencies mode and Path mode |
| What if | `/plugins/blast-radius/what-if/` | Select devices, power panels, power feeds, circuits and cables, and simulate their failure |
| Single points of failure | `/plugins/blast-radius/single-points-of-failure/` | Ranked list, filter by site, sort by devices, VMs or services, link to the simulation |

The explorer, the What if page and the SPOF page are in the Plugins menu, under Blast Radius. The graphs use [Cytoscape.js](https://js.cytoscape.org/) 3.30.4, vendored in the plugin static files (no CDN).

## REST API

All endpoints are read-only and return JSON. Objects are named by their key, `app_label.model:pk`, for example `dcim.device:9`.

| Endpoint | Answer |
|----------|--------|
| `GET /api/plugins/blast-radius/devices/<id>/impact/` | Change impact of a device: impacted assets with paths, what it depends on, contacts, graph |
| `GET /api/plugins/blast-radius/impact/?object=<key>&hops=<n>` | Change impact of any object of the graph |
| `GET /api/plugins/blast-radius/dependencies/?source=<key>&types=<label,...>&direction=downstream\|upstream\|any&max_depth=<n>&max_results=<n>` | Dependencies mode |
| `GET /api/plugins/blast-radius/path/?a=<key>&b=<key>&max_hops=<n>&max_paths=<n>&shortest=true\|false` | Path mode |
| `GET /api/plugins/blast-radius/devices/<id>/failure/` | Failure simulation of a device |

```bash
curl -s -H "Authorization: Bearer nbt_<key>.<token>" \
  "http://localhost:8000/api/plugins/blast-radius/dependencies/?source=dcim.powerfeed:51&types=virtualization.virtualmachine"
```

## Command line

```bash
manage.py blast_radius dmi01-scranton-rtr01                      # change impact of a device
manage.py blast_radius --hops 2 feed:"Scranton Feed A"           # change impact, 2 hops at most
manage.py blast_radius --failure circuit:KKDG4923 circuit:1002840283   # failure of several objects
manage.py blast_radius --path ncsu117-distswitch1 ncsu128-distswitch1  # paths between two objects
manage.py blast_radius --path --all-paths --hops 10 A B          # every path within 10 hops
manage.py blast_radius --relations dmi01-scranton-rtr01          # direct relations
manage.py blast_radius --spof --site DM-Scranton                 # single points of failure
manage.py blast_radius_inventory                                 # what the data contains, per layer
manage.py seed_blast_radius_demo                                 # add the demo objects (idempotent)
```

A bare name is a device. Other objects take a prefix: `panel:`, `feed:`, `circuit:` (circuit ID), `network:` (provider network), `cable:` (cable ID), `cluster:`, `vm:`, `tunnel:`, `l2vpn:`, `vlan:` (VLAN ID).

## Configuration

```python
PLUGINS = ["netbox_blast_radius"]

PLUGINS_CONFIG = {
    "netbox_blast_radius": {
        "root_roles": ["core-switch"],
        "root_provider_networks": True,
        "root_circuit_types": ["internet"],
        "role_tiers": ["core-switch", "router", "distribution-switch", "tor-switch", "access-switch"],
    },
}
```

| Setting | Default | Meaning |
|---------|---------|---------|
| `root_roles` | `["core-switch"]` | Device role slugs that traffic must reach |
| `root_provider_networks` | `True` | Provider networks are roots |
| `root_circuit_types` | `["internet"]` | Circuit type slugs that lead to an unmodeled network, so they are roots |
| `role_tiers` | see above | Fallback for a site that reaches no root: its devices of the first role found in this list become roots |

## Installation

The plugin needs NetBox 4.7 and `networkx`.

```bash
source /opt/netbox/venv/bin/activate
pip install -e /path/to/netbox-blast-radius
```

Add the plugin to `PLUGINS` in `configuration.py` and restart NetBox. There is no migration: the plugin has no model.

The local development environment (NetBox from source, PostgreSQL and Redis in Docker, demo data) is described in [dev/README.md](dev/README.md).

## Demo data

The NetBox demo data has cables, circuits and power outlets, but no tunnel, no L2VPN, no cabled power feed, no cluster host and no object custom field. `seed_blast_radius_demo` adds a small, realistic set on top of it, tagged `blast-radius-demo`, and can run again without creating anything twice:

| Layer | Added objects |
|-------|---------------|
| Power | A and B feeds (`Panel 1`, `Panel 2`) for both campus core switches; `Scranton Utility Panel` and `Scranton Feed A` for the Scranton PDU |
| Virtualization | Two hosts `dmi01-scranton-esx01` and `esx02` cabled to the switch and the PDU, cluster `DM-Scranton-vSphere`, 4 VMs (`dm-erp01` pinned to `esx01`) with an interface and an IP each |
| VPN | Tunnel `DMVPN-DM`: hub `dmi01-scranton-rtr01`, 12 spokes; peer tunnel `Stamford-Yonkers`; tunnel and outside IP addresses |
| L2VPN | VPLS `DM-Voice` on the voice VLAN 200 of Scranton, Stamford and Nashua, carried by the router-to-switch link |
| Contacts | Existing Dunder-Mifflin contacts on the hub router, the cluster and the tunnel; `NCSU Network Operations` on the core switches and the dark fibers; `Level 3 NOC` on the MPLS circuits |
| Custom field | `wan_hub`, an object custom field to a device, set on every branch router |
| Journal | One entry on the hub router |

## Tests

```bash
cd /path/to/netbox/netbox
python manage.py test netbox_blast_radius --keepdb
```

26 tests cover relation discovery (the four patterns), redundancy (a dual-homed switch survives one core and one uplink), change impact (redundancy ignored, paths kept), paths (direction and links), hub, spoke and peer tunnels, A and B power feeds, the Dependencies endpoint with a type filter, and permissions (no view permission, hidden objects).

## Permissions

The analyses run on all NetBox data, so the answer is correct. Every page and endpoint then shows only the objects the user may view, with NetBox object permissions (`restrict(user, "view")`). A path step that the user may not view is shown as a hidden object, so the path keeps its length. The tabs need the view permission of their model; the plugin pages need `dcim.view_device`.

## Limits

- A dependency that NetBox does not hold does not exist for the plugin: routing sessions, underlay paths of an overlay, application dependencies.
- The answer is as good as the cabling: incomplete cable paths, uncabled devices and power ports without cables change it.
- Roots are a design choice made in the configuration.
- Change impact is exposure, not outage.
- The graph is rebuilt on each request (0.3 s on the demo data). Larger instances need a cache refreshed on change events, or a graph database such as Apache AGE.

[DEMO.md](DEMO.md#limits-and-next-steps) has the full list and the next steps.

## Code layout

```text
netbox_blast_radius/
  graph.py          build_graph(): the five layers, node and edge attributes, contacts to notify
  relations.py      discover_relations(), EDGE_CLASSES (impact or context)
  impact.py         dependency graph, change impact, Dependencies mode, Path mode
  simulation.py     failure simulation, roots, single points of failure
  permissions.py    filters every answer by the objects the user may view
  views.py          tabs, explorer, What if and SPOF pages
  api/              REST endpoints
  management/       blast_radius, blast_radius_inventory, seed_blast_radius_demo
  templates/, static/   pages, graph script, Cytoscape.js
  tests/
docs/               draw.io SVG diagrams
dev/                local environment: docker-compose.yml, configuration.py, README.md
```
