# netbox-graph-explorer

A proof-of-concept NetBox plugin that answers one question from the data already in NetBox: **if I change this asset, which other assets are impacted?** It also answers the questions around it: what does this asset depend on, how are two assets linked, what really breaks if it fails, and where are the single points of failure.

No plugin table: the plugin reads NetBox and builds a graph in memory with [networkx](https://networkx.org/), once per process, then keeps it up to date from the NetBox change log. The graph holds every relation between two NetBox objects: foreign keys, many-to-many fields, generic (polymorphic) keys, object custom fields, the models of other plugins and [custom objects](https://github.com/netboxlabs/netbox-custom-objects). Curated rules on top of it give a direction to cables, power, virtualization and tunnels.

> [!IMPORTANT]
> This is a proof of concept for NetBox 4.7, tested on the NetBox demo data plus a small seed of demo objects, with `netbox-custom-objects` 1.0.0. Read [the limits of this PoC](#limits-of-this-poc) before you trust an answer. [DEMO.md](DEMO.md) shows nine scenarios with their real output.

## Contents

- [What it answers](#what-it-answers)
- [Architecture](#architecture)
- [How the graph is built, used and queried](#how-the-graph-is-built-used-and-queried)
- [Rules on top of the graph](#rules-on-top-of-the-graph)
- [Change impact and failure are two different questions](#change-impact-and-failure-are-two-different-questions)
- [Filters and limits](#filters-and-limits)
- [Performance](#performance)
- [Close to Infrahub Graph Traversal](#close-to-infrahub-graph-traversal)
- [Does it use a graph database?](#does-it-use-a-graph-database)
- [User interface](#user-interface)
- [REST API](#rest-api)
- [Command line](#command-line)
- [Use it from Python](#use-it-from-python)
- [Configuration](#configuration)
- [Installation](#installation)
- [Demo data](#demo-data)
- [Tests](#tests)
- [Permissions](#permissions)
- [Limits of this PoC](#limits-of-this-poc)
- [Code layout](#code-layout)

## What it answers

| Question | Where | Example from the demo |
|----------|-------|-----------------------|
| If I change A, which assets are impacted? | Impact tab, Dependency explorer, `graph_explorer A` | A change on `dmi01-scranton-rtr01` reaches 114 assets: the 12 branch routers that name it as their WAN hub and what sits behind them, the Scranton switch, ESXi hosts, cluster and 4 VMs, 2 tunnels, a voice L2VPN, 2 applications (custom objects) and 32 IP addresses |
| Any type, any relation? | The same, on any object | A change on the site `DM-Scranton` reaches its 7 prefixes (generic `scope` key) and the 2 applications whose `site` field points to it |
| Only some types, layers, within some hops? | The same, with the type, layer, depth and result filters | Only the tunnels within 3 hops of `dmi01-scranton-rtr01`: `DMVPN-DM` and `Stamford-Yonkers` |
| What does A depend on? | Impact tab, Dependency explorer | `dm-erp01` depends on its cluster, both ESXi hosts, the switch, the router, two circuits, the MPLS cloud, the PDU, a feed and a panel |
| Which objects of type T sit behind A? | Dependency explorer, Dependencies mode | 4 virtual machines behind `Scranton Feed A` |
| How are A and B linked? | Dependency explorer, Path mode | `ncsu117-distswitch1` and `ncsu128-distswitch1`: 2 paths of 8 hops, one through each core switch |
| If A fails, what loses service? | What if page, `graph_explorer --failure A` | `ncsu-coreswitch1` fails: nothing, the buildings keep the second core switch |
| Where are the single points of failure? | Single points of failure page | `Scranton Feed A`: 5 devices, 4 VMs, 2 services |
| What is A directly linked to? | Dependencies tab, on every model | Forward and reverse fields, generic relations, object custom fields and custom object fields, each classed impact or context |

## Architecture

![Architecture: NetBox data, graph builder, two analyses, UI, API and CLI](docs/architecture.drawio.svg)

- `graph.py` reads NetBox and builds one typed graph with five curated layers.
- `references.py` adds the sixth layer: every other stored link between two objects, of any model.
- `impact.py` turns it into a dependency graph and answers change impact, dependencies and paths.
- `simulation.py` answers failures: power, reachability of the roots, redundancy, and single points of failure.
- `relations.py` does not use the graph: it lists the direct relations of one NetBox object.
- `permissions.py` filters every answer by what the user may view.

The diagrams are draw.io SVG files: open them in draw.io to edit them.

## How the graph is built, used and queried

![Graph lifecycle: build from the database, derive views, query with networkx, filter by permission](docs/graph-lifecycle.drawio.svg)

### 1. Build: `graph.build_graph()` and `references.add_references_layer()`

Each process builds the graph once, on first use, then keeps it up to date (see [Kept up to date from the change log](#kept-up-to-date-from-the-change-log)). There is no plugin table. The build reads NetBox through the Django ORM, layer by layer. The five curated layers come first, with their own rules:

| Step | What it reads | Nodes | Edges, from supplier to dependent | Queries on the demo |
|------|---------------|-------|-----------------------------------|---------------------|
| Devices and circuits | `Device` with role and site, `CircuitTermination` for the circuit sites, `Circuit`, `ProviderNetwork` | every device, circuit and provider network | none | 40 |
| Physical | every `CablePath` that is not a power path; each element of `CablePath.path` is resolved to its owner (the device of an interface or a port, the circuit of a termination) | none | one edge per cable, or per circuit hop, between two owners | 7 |
| Power | `PowerPanel`, `PowerFeed`, the `CablePath` of each cabled `PowerPort`, and the last hop of every path resolved in bulk | panels, feeds | panel to feed; feed or PDU to device | 7 |
| Virtualization | `Device.cluster`, `VirtualMachine.cluster`, `VirtualMachine.device` | clusters, VMs | host to cluster, cluster to VM, host to pinned VM | 2 |
| Services | `TunnelTermination`, `L2VPNTermination`, tagged and untagged VLANs of the terminated VLANs, `IPAddress.assigned_object` | interfaces that a service uses, tunnels, L2VPNs, VLANs, IPs | device to interface, interface to tunnel, L2VPN, VLAN or IP, VLAN to L2VPN | 22 |
| Context | sites with devices, `ContactAssignment` | sites, contacts | site to device, contact to object | 19 |
| References | every other stored link, see [the references layer](#the-references-layer-every-other-relation) | every object that holds or receives a link | from the referenced object to the holder | 140 |

The curated layers give 450 nodes and 558 edges on the demo data. With the references layer, the `networkx.MultiDiGraph` has 6,936 nodes and 11,451 edges, built in about 0.8 s with 235 SQL queries.

### Kept up to date from the change log

`cache.GRAPH` holds the graph of the process. Every page and API endpoint of the plugin uses it; the command line and the background job build their own.

- **Built once.** The first use builds the graph and notes the last entry of the NetBox change log (`core.ObjectChange`).
- **Updated before each use.** One query reads the change log entries made since then, by any web or background worker: the change log is the event stream that every process shares. A NetBox signal fires only in the process that makes the change, so it cannot update the other workers.
- **A changed object** gets its references read again (its fields, its tags, its custom fields, the links of custom objects), and its dependency edges derived again. A deleted object leaves the graph. A renamed object gets its name loaded again when it is shown.
- **A change that can move a curated rule** (a device, a cable, a port, a power object, a circuit, an IP address, a VLAN, a VM, a cluster, a tunnel, a contact...) builds the five curated layers again and keeps the references layer: 0.5 to 1 s on the demo.
- **A full build** happens after more than `graph_max_changes` changes at once (500), after a change to a custom field or a custom object type, and when the graph is older than `graph_max_age` (one hour). The age limit catches the changes that NetBox does not log: a script in `nbshell`, a bulk `QuerySet.update()`, a database restore.
- **One request at a time per process** uses the graph, because an update changes it in place. A query takes a few milliseconds, so the wait is short.

On the demo, a page that reuses the graph spends 29 ms and 1 query on it, against 0.8 s and 235 queries for a build.

A node key is `<app_label>.<model>:<pk>`, so any NetBox object maps to one node and back. The curated layers load each object, so their nodes carry a name and a URL. The references layer reads only keys (`values_list`), so its nodes get their name and URL from `describe()` when an answer shows them, with one query per type. Loading all 6,936 names would take 2.5 s, three times the build, because of `__str__()` and `get_absolute_url()`. Real data from the demo:

```python
graph.nodes["dcim.device:9"]
{'model': 'dcim.device', 'pk': 9, 'name': 'dmi01-scranton-rtr01', 'url': '/dcim/devices/9/',
 'verbose_name': 'device', 'role': 'router', 'site': 'DM-Scranton', 'site_pk': 10}

graph.nodes["ipam.prefix:68"]       # a references node, before describe()
{'model': 'ipam.prefix', 'pk': 68, 'verbose_name': 'prefix'}

# the prefix depends on its site, through the generic key `scope`
('dcim.site:10', 'ipam.prefix:68', {'layer': 'references', 'edge_class': 'context', 'relation': 'scope'})

# a cable from the router to its MPLS circuit
('dcim.device:9', 'circuits.circuit:10',
 {'layer': 'physical', 'edge_class': 'impact', 'relation': 'dcim.cable', 'cables': (3,), 'label': 'GigabitEthernet0/0/0 - term Z'})

# the PDU outlet that powers the router
('dcim.device:41', 'dcim.device:9',
 {'layer': 'power', 'edge_class': 'impact', 'relation': 'dcim.poweroutlet', 'cables': (77,), 'label': 'Outlet 1 - PSU0'})

# the hub termination of the DMVPN tunnel
('dcim.interface:1641', 'vpn.tunnel:2',
 {'layer': 'services', 'edge_class': 'impact', 'relation': 'vpn.tunneltermination', 'role': 'hub'})
```

In a curated layer, `relation` is the NetBox model that holds the link (`cable`, `power outlet`, `tunnel termination`). In the references layer, it is the field name (`scope`, `device_type`, `wan_hub`, `servers`). The UI shows it as the relationship name. `edge_class` comes from the single mapping `EDGE_CLASSES` in `relations.py`. `cables` lets a simulation cut one cable.

### The references layer: every other relation

`ReferenceReader` walks `apps.get_models()`, so it covers NetBox, every installed plugin and the generated models of custom objects. It reads each kind of link with one bulk query, without loading the objects, and makes it an edge from the referenced object to the holder: **the holder depends on what it references**. A device depends on its site, device type, role, platform, tenant and tags; a change on a device type impacts every device of that type.

| Stored as | Read from | Example from the demo |
|-----------|-----------|-----------------------|
| Foreign key, one-to-one | `model._meta.concrete_fields`, one `values_list("pk", <every key column>)` per model | `device.site`, `interface.device`, `device.primary_ip4` |
| Many-to-many | the through table of each field | `interface.tagged_vlans`, `configcontext.sites` |
| Generic (polymorphic) key | every `GenericForeignKey` in `_meta.private_fields`, one query per model | `prefix.scope`, `ipaddress.assigned_object`, `service.parent` |
| Link record | `LINK_MODELS` in `relations.py`: a record that only links its generic object to another object becomes one direct edge | tag on a device (`extras.TaggedItem`), circuit group assignment, FHRP group assignment |
| Object and multi-object custom field | `custom_field_data` of each model that has the field | `wan_hub` on the branch routers |
| Custom object field | object field: a foreign key; multi-object: a many-to-many; polymorphic object: a generic key; polymorphic multi-object: the plugin link table `custom_objects_<id>_<field>` | `application.site`, `.servers`, `.frontend`, `.backends` |

Left out:

- **Bookkeeping, schema and user records**: change log, cached values, jobs, bookmarks, notifications, subscriptions, event rules, saved filters, custom object type definitions, and the `users` app (owners, users). Nothing depends on them. The list is `IGNORED_APPS` and `IGNORED_MODELS` in `relations.py`.
- **Links that a curated layer models with its own rules**: cable terminations, tunnel terminations, L2VPN terminations and contact assignments.
- **Denormalized fields** that start with `_` (`_site`, `_path`): they repeat another relation.
- **The models of the `reference_excluded_models` setting**: journal entries and image attachments by default. A note or a picture is about an object; it does not depend on it.

### 2. Derive views of the same graph

| View | Type | Content | Used by |
|------|------|---------|---------|
| `physical_graph()` | `MultiGraph`, undirected | devices, circuits, provider networks and the cabling | roots, failure simulation, SPOF |
| `find_roots()` | set of node keys | devices of the root roles, provider networks, circuits of the root types, and the highest-tier devices of a site that reaches no root | dependency graph, failure simulation |
| `dependency_graph()` | `DiGraph`, an edge A to B means "B depends on A" | power, virtualization and services edges as they are; cables oriented away from the roots; hub-to-spoke and peer-to-peer tunnel edges; then every reference, unless a curated edge already links the same two objects | change impact, Dependencies mode, Path mode |
| `Explorer.linked`, `Explorer.referenced`, `Explorer.everything` | `Graph`, undirected | the curated links; then with the references; then with the context layer too | Dependencies mode "connected in any way" (`referenced`), Path mode when there is no dependency path |

A cable has no direction, so `dependency_graph()` gives it one. For each root, a breadth-first search measures the distance of every object without crossing another root. On each cable, the end that is farther from a root depends on the end that is nearer. A branch router therefore depends on both of its upstream circuits, and nothing depends "back" through the MPLS cloud. Cabling that reaches no root gets both directions.

![The dependency layers on the Scranton chain of the demo data](docs/dependency-layers.drawio.svg)

### 3. Query with networkx

| Question | Algorithm | Where |
|----------|-----------|-------|
| Change impact (what a change on A impacts) | `nx.single_source_shortest_path(dependency_graph, A, cutoff=max_depth)`: a breadth-first search that keeps the shortest path to each object, on an `nx.subgraph_view()` of the chosen layers. Then keep the target types, hide the parts of a result, sort by hops, cut at max results. | `Explorer.change_impact()` |
| Depends on (what A needs) | The same search on `dependency_graph.reverse(copy=False)`, a reversed view with no copy | `Explorer.change_impact()` |
| Dependencies mode | The same search, downstream, upstream or on `Explorer.referenced` (any direction) | `Explorer.dependencies_of()` |
| Path mode | `nx.shortest_simple_paths()` (Yen's algorithm, shortest first) on the dependency graph in both directions, then on `linked`, then on `referenced`, then on `everything`; stop at max depth and max paths. A shared tag or device type links two objects in 2 hops, so the curated links come first. | `Explorer.paths_between()` |
| Failure simulation | Power: a fixpoint over the power edges (a node goes dark when all its inputs are dark or cut). Reachability: `nx.node_connected_component()` of the roots before and after removing the failed nodes and cables. Then the virtualization, services and contact rules. | `Simulation.run()` |
| Single points of failure | `nx.articulation_points()` and `nx.bridges()` on the simple physical graph, plus every power object; one failure simulation per candidate | `single_points_of_failure()` |

Every answer then goes through `permissions.py` before it reaches the HTML page, the JSON response or the command output.

## Rules on top of the graph

- **Tunnels.** A change on a hub reaches every spoke. A change on a peer reaches the other peer. A change on a spoke reaches only the tunnel.
- **References.** The holder depends on what it references. Where a curated layer already links two objects, its edge wins and the reference is left out: the cable orientation and the tunnel rules stay as they are.
- **Parts.** An interface, a port, a bay, a module or a port mapping is part of its device; a VM interface or disk is part of its VM; a component template is part of its device type. The parts of the source appear in the paths, not in the results. The parts of a result are listed only when the result itself is not, so a change on a router lists the impacted devices, not their 900 interfaces. A type filter that asks for a part type (`interface`) lists every part.
- **VLANs.** A VLAN depends on the interfaces that carry it, and an L2VPN on its VLAN and interface terminations.
- **IP addresses** depend on their interface, so on its device or VM.
- **Contacts** are never traversed. The answer lists the contacts of the source, of every shown result and of the sites of the shown devices.

### Failure simulation, step by step

What can fail: a device, a site, a location or a rack, a cable, an interface, a front or rear port, a power panel or feed, a circuit, a provider network, a cluster, a VM, a VLAN, a tunnel and an L2VPN. A site, a location (with its child locations) or a rack fails every device in it, as in a power cut of a building or a room. A port fails as its cable, which the physical layer can cut; a port without a cable cannot fail. Other objects (a tag, a tenant, a device type, an application) do not fail: a change on them is a change impact question.

1. **Power.** A powered object goes dark when every one of its power inputs is gone: failed supplier or failed cable. A device with an A feed and a B feed survives one panel.
2. **Reachability.** The objects that reached a root before the failure and no longer reach one are isolated. Redundant uplinks keep a device up.
3. **Circuits.** A circuit whose device at one end is down is degraded.
4. **Virtualization.** A cluster is down when every host is down, degraded when some are. A VM is down when its pinned host or its cluster is down.
5. **Services.** An interface is down with its device; a VLAN when every interface that carries it is down; a tunnel when every hub, a peer, or every spoke is down (degraded when some spokes are); an L2VPN when fewer than two terminations remain.
6. **Contacts** of every failed or impacted object are listed with the reason to notify them.

### Direct relations: the four storage patterns

`discover_relations(obj)` works on any NetBox object, plugin object or custom object, by ORM introspection, without the graph:

1. **Forward fields**: foreign keys, one-to-one and many-to-many fields, tags included, and generic foreign keys.
2. **Reverse fields**: every reverse relation, hidden ones included (`related_name="+"`): the devices whose primary IP is this address, the custom objects whose multi-object field lists this object. Each is labeled `<holder type> (<field>)`, for example `interface (device)` or `Application (site)`.
3. **Generic relations stored as a content type and an id**: every `GenericForeignKey` of every installed model, found from the model metadata (19 in NetBox 4.7 outside the bookkeeping models: contact assignments, IP address assignments, prefix and VLAN group scopes, cable terminations, services...), and the polymorphic fields of custom objects. For a device or a VM, the plugin also queries them on its components, so the IPs and cables of its interfaces show up with `via <interface>`. A link record shows its other end: the cable, not the cable termination row.
4. **Object and multi-object custom fields**: objects whose custom field points to this object, and objects this object points to.

Each relation is classed **impact** or **context** by `EDGE_CLASSES` in `relations.py`, keyed by the model on the other side of the relation. Change this mapping to tune the classification.

## Change impact and failure are two different questions

![Change impact versus failure simulation on ncsu-coreswitch1](docs/change-vs-failure.drawio.svg)

Change impact lists **exposure**: every asset that depends on the changed one, whatever the redundancy. It answers the CAB question "who must know, what must we watch". Failure simulation lists **outage**: only what loses every path to a root, after power, redundancy and service rules. The same core switch has 12 impacted assets on a change and none on a failure.

## Filters and limits

Change impact and Dependencies mode take four optional filters. **By default, an answer keeps the 200 closest results** (the `default_max_results` setting), at any depth, through every layer, and says when the list was cut. A max results of 0 lifts the limit. In Python, `Explorer` has no default limit: the caller passes its own `Limits`.

| Filter | Effect | Impact tab and explorer | API parameter | Command option |
|--------|--------|-------------------------|---------------|----------------|
| Target types | Keep only these types in the results. The search still goes through the other types, so a tunnel two hops away through an interface is found, and its path shows the interface. | Target types | `types=tunnel,ipaddress` | `--types tunnel,ipaddress` |
| Layers | Follow only the edges of these layers: `physical`, `power`, `virtualization`, `services`, `references`. Without `references`, the answer is the curated one. | Layers | `layers=physical,power` | `--layers physical,power` |
| Max depth | Stop the search after this many hops | Max depth | `max_depth=3` | `--max-depth 3` (or `--hops 3`) |
| Max results | Keep only the closest results, by hops then by name, and say that the list was cut. Empty: 200. 0: no limit. | Max results | `max_results=50`, `max_results=0` | `--max-results 50`, `--max-results 0` |

Types accept any model: the label (`vpn.tunnel`, `ipam.prefix`), the short name when only one model has it (`tunnel`, `prefix`, `devicetype`), the name of a custom object type (`application`), and the aliases `vm`, `ip`, `feed`, `panel` and `network`. In the UI, the type list holds the types present in the graph (68 on the demo), the curated assets first, then one group per app.

Example: only the tunnels that depend on the hub router, within 3 hops. `Stamford-Yonkers` is there because both of its peers name the hub in their `wan_hub` custom field; follow only the curated layers to leave that link out:

```text
$ manage.py graph_explorer dmi01-scranton-rtr01 --types tunnel --max-depth 3
Change on device dmi01-scranton-rtr01

Impacted by the change (2)
  Tunnels (2)
    2  DMVPN-DM   via dmi01-scranton-rtr01 Tunnel0
    3  Stamford-Yonkers   via dmi01-stamford-rtr01 > dmi01-stamford-rtr01 Tunnel1

Depends on (0)

Contacts to notify (3)
  Dwight Schrute: Operational contact of device dmi01-scranton-rtr01; Operational contact of site DM-Scranton
  Michael Scott: Administrative contact of site DM-Scranton; Administrative contact of tunnel DMVPN-DM
  Pamela Halpert: Administrative contact of site DM-Scranton
```

With `--layers physical,power,virtualization,services`, only `DMVPN-DM` is left.

The same filters on the Impact tab: `/dcim/devices/9/impact/?target_types=vpn.tunnel&max_depth=3&layers=services&layers=physical`.

The filters apply to both lists, "impacted by the change" and "depends on". The contacts follow the shown results.

Path mode is different: it lists paths, and the number of paths between two objects can grow very fast with the depth. It keeps a default of 10 hops and 10 paths, which you can raise.

## Performance

Measured on the demo data (74 devices, 184 VMs, 6,936 graph nodes), NetBox 4.7.5 from source, Python 3.13, `DEBUG` on, warm process, median of 5 runs:

| Step | Time | SQL queries |
|------|------|-------------|
| `build_graph()`, the five curated layers (450 nodes) | 255 ms | 97 |
| `add_references_layer()` (6,936 nodes, 11,451 edges) | 420 ms | 140 |
| `dependency_graph()` and roots | 100 ms | 0 |
| `Explorer()`: all of the above, once per process | 770 ms | 235 |
| A page that reuses the graph: change log check | 1 ms | 1 |
| Change impact of the hub router or of a site (default 200 results) | 28 ms | 1, plus one per shown type the first time |
| Path mode between two routers | 1 ms | 1 |
| What if: failure of the hub router, or of a whole site | 90 ms | 1 to 2 |
| What if search field, one search across the 17 types | 40 ms | 17 |
| A logged change applied to the graph: one object, or the curated layers again | 40 ms, or 0.5 to 1 s | a few, or 97 |
| Single points of failure (background job, one simulation per candidate) | 0.8 s | 114 |

The first request of a new process also loads the NetBox URL configuration and the GraphQL schema, about 10 s, whatever the plugin does.

What this means:

- **The build is the cost, the query is not.** So the graph is built once per process and updated from the change log. Max depth and max results save little computation; they keep the answer small: fewer rows, fewer names to load, a lighter JSON response, and a graph the browser can draw.
- **The references layer is most of the build.** It reads every relation of every model, with one query per model or per field; the cost grows with the number of rows.
- **On a large network, max depth also bounds the search.** Without it, a change impact visits the whole connected part of the graph below the source.
- **The single points of failure run in a background job**, because their cost grows with the number of candidates. The page shows the last result.

### At a larger scale

networkx alone, on synthetic graphs of the same shape (the database reads come on top):

| Size | Objects | Relations | Build | Peak memory | Change on a shared object, all hops | Max depth 2 |
|------|---------|-----------|-------|-------------|-------------------------------------|-------------|
| Demo | 7,000 | 11,000 | 0.3 s | 15 MiB | 5 ms | under 1 ms |
| ×10 | 70,000 | 110,000 | 3.3 s | 146 MiB | 177 ms | 1 ms |
| ×50 | 350,000 | 550,000 | 21 s | 765 MiB | 0.7 s | 6 ms |
| ×100 | 700,000 | 1.1 million | 46 s | 1.5 GiB | 2.9 s | 1 ms |

With the build done once per process, the queries stay fast at ×100. What remains:

- **Each process keeps its own graph.** NetBox runs several web workers, each with its own copy: at ×100, about 1.5 GiB each, and one build per worker after each restart. The next step is one shared graph process, or a more compact library such as rustworkx or igraph.
- **A curated change rebuilds the curated layers.** At ×100 that takes tens of seconds after each cable or interface change. The next step is to update the cable orientation and the power paths in place.
- **A change on a shared object** (a site, a device type, a tag) can reach hundreds of thousands of objects: the default of 200 results keeps the page usable.

## Close to Infrahub Graph Traversal

The Dependency explorer follows the two modes of Infrahub Graph Traversal (Infrahub 1.10 and later), on NetBox data:

| Infrahub Graph Traversal | netbox-graph-explorer |
|--------------------------|---------------------|
| Dependencies mode: source object, target kinds, max depth, max results | Dependencies mode: source, target types, direction, max depth, max results |
| Each target with its path, select a result to highlight it | Each result with its path and relationship names, select a row to highlight it |
| Path mode: shortest paths only, or every path | Path mode: shortest paths only, or every path within the max depth, up to the max paths |
| `InfrahubReachableNodes` GraphQL query | `GET /api/plugins/graph-explorer/dependencies/` |
| The schema decides which relationships to follow | Every stored relation is followed; the curated layers decide where the field direction is wrong (cables oriented from the roots, tunnel roles), and the layer filter narrows the search |
| Exposure, not impact | Change impact is exposure; failure simulation adds the redundancy rules that Infrahub leaves to custom checks |
| Branch and time on every edge | Not available: the graph is the current state of NetBox |
| Graph database (Neo4j), traversal in Cypher | Relational database, graph built in Python once per process and updated from the change log; see [Does it use a graph database?](#does-it-use-a-graph-database) |
| Layered graph, result list beside it, path highlighted with relationship names | The same: see [The graph view](#the-graph-view) |

## Does it use a graph database?

No. The plugin does not use [Apache AGE](https://age.apache.org/), the PostgreSQL extension that adds a graph and openCypher queries, or any other graph database. NetBox keeps its data in plain PostgreSQL tables. On each request, the plugin reads them with the Django ORM and builds the graph in Python memory with networkx.

Why not, for this PoC:

- **The graph is small.** The demo has 6,936 nodes and 11,451 edges. networkx answers a change impact in about 25 ms. A Cypher query would not answer faster at this size; the cost is the build (0.8 s, once per process), not the query.
- **AGE does not remove the build.** NetBox writes to its own tables, not to an AGE graph. To use AGE, the plugin must copy every object and every relation into the graph, and keep the copy in sync on every change: a full load, then one update per change event. That is the same work as a graph cache, plus a second store to keep correct.
- **It changes the database.** `CREATE EXTENSION age` needs a privileged user, and the library must be installed on the PostgreSQL server. Many managed PostgreSQL services do not offer AGE. A NetBox plugin that needs a database extension is harder to install than one that needs `pip install`.
- **The rules are Python.** Cable orientation from the roots, tunnel roles and redundancy are not plain traversals. They stay in Python with or without a graph store.

When AGE (or another graph store) starts to pay off:

- The instance is large (hundreds of thousands of objects), so even a cached in-memory graph is too big or too slow to rebuild.
- Users write their own traversals, with patterns, depths and filters, and openCypher is the language they want.
- The graph must follow `netbox-branching` branches or keep a history, as Infrahub does with a branch and a time on every edge.

The next step before a graph database is cheaper: keep the graph in memory between requests, and update it from NetBox change events (`EVENTS_PIPELINE`, or a background job). Plain PostgreSQL recursive queries (`WITH RECURSIVE`) are another option for one fixed traversal, without a new extension.

## User interface

| Page | URL | Content |
|------|-----|---------|
| Impact tab | `/<object>/impact/` on every model with a page, plugin models included | Filter bar (target types, layers, max depth, max results), change impact with the dependency graph, impacted assets with their paths, what the object depends on, contacts to notify; buttons to simulate a failure and to open the explorer |
| Dependencies tab | `/<object>/dependencies/` on every model with a page | Direct relations, impact and context columns, with the storage pattern of each |
| Dependency explorer | `/plugins/graph-explorer/explorer/` | Dependencies mode and Path mode. The object lists offer the curated assets; any object works as a source through `?source=<key>`, from its Impact tab or from a link, for example `?source=netbox_custom_objects.table3model:1` |
| What if | `/plugins/graph-explorer/what-if/?objects=<key>` | One search field across every type that can fail; select one or more objects and simulate their failure. The Impact tab and the SPOF page link to it with the object selected |
| Single points of failure | `/plugins/graph-explorer/single-points-of-failure/` | The result of the last background run: ranked list, filter by site, sort by devices, VMs or services, link to the simulation. The run time and the next run are shown; "Run now" (permission `core.add_job`) queues a run |

A tab needs a URL route for its model; NetBox skips a tab without one. Custom object pages build their own routes, so they get no plugin tab: open a custom object in the explorer instead.

The explorer, the What if page and the SPOF page are in the Plugins menu, under Graph Explorer.

### The graph view

![Dependency explorer: the VMs and applications behind Scranton Feed A, with the path to the ERP application highlighted](docs/explorer-graph.png)

The graph follows the Infrahub Graph Traversal view, inside the NetBox look:

- **Columns are hops.** The source sits in the middle. What it depends on is on the left, what a change impacts is on the right, one column per hop. A path reads from its start on the left to its end on the right. A failure spreads from the failed objects on the left. A hop with more than 12 objects wraps into several columns. The toolbar switches to top to bottom.
- **Each object is a card** with its name and its type. The border tells its role: changed or failed (red), impacted or down (orange), depends on (indigo), result (purple), degraded (yellow), healthy (green), on a path (neutral). Only the source, a failed object and a single path end carry a badge.
- **Links are thin and neutral.** A link from a curated layer is solid, a reference is dashed, a context link is dotted.
- **The results are beside the graph.** Select a result to highlight its path in the NetBox primary colour, with the relationship name on each link, and to zoom to it. The list then shows the steps of the path. Filter the list by name. A row of the result tables below the graph does the same.
- **Select an object** in the graph to highlight the path to it, or its direct links when it is not a result. Double-click it, or use the open button of the toolbar, to open its page.
- **Toolbar:** zoom out, fit, zoom in, direction, every relationship name, open the selected object.
- A large answer starts at a readable zoom on the source, instead of a frame of dots. Fit shows everything.
- The view follows the NetBox light and dark themes. Motion follows the reduced motion setting of the system.

How it is built: [Cytoscape.js](https://js.cytoscape.org/) 3.30.4, vendored in the plugin static files (no CDN), draws the links and handles zoom and pan. The cards are HTML elements in a layer that follows the Cytoscape viewport, so their text stays sharp at any zoom and takes the NetBox fonts and colours from CSS. The layout is computed in `graph_explorer.js`: a breadth-first search gives the column of each object, and a few barycenter sweeps order each column to reduce crossings. There is no PNG export: a canvas export would lose the HTML cards.

## REST API

All endpoints are read-only and return JSON. Objects are named by their key, `app_label.model:pk`, for example `dcim.device:9`.

| Endpoint | Answer |
|----------|--------|
| `GET /api/plugins/graph-explorer/devices/<id>/impact/?types=&layers=&max_depth=&max_results=` | Change impact of a device: impacted assets with paths, what it depends on, contacts, graph, `truncated` flags |
| `GET /api/plugins/graph-explorer/impact/?object=<key>&types=&layers=&max_depth=&max_results=` | Change impact of any object of the graph, custom objects included |
| `GET /api/plugins/graph-explorer/dependencies/?source=<key>&types=&layers=&direction=downstream\|upstream\|any&max_depth=&max_results=` | Dependencies mode |
| `GET /api/plugins/graph-explorer/path/?a=<key>&b=<key>&max_hops=10&max_paths=10&shortest=true\|false` | Path mode |
| `GET /api/plugins/graph-explorer/devices/<id>/failure/` | Failure simulation of a device |
| `GET /api/plugins/graph-explorer/failable/?q=` | The objects that can fail, of every type at once, in the format of a NetBox list (the What if search field reads it) |

```bash
curl -s -H "Authorization: Bearer nbt_<key>.<token>" \
  "http://localhost:8000/api/plugins/graph-explorer/impact/?object=dcim.device:9&types=tunnel&max_depth=3"
```

## Command line

```bash
manage.py graph_explorer dmi01-scranton-rtr01                          # change impact of a device
manage.py graph_explorer dmi01-scranton-rtr01 --types tunnel --max-depth 3
manage.py graph_explorer feed:"Scranton Feed A" --types vm --max-results 10
manage.py graph_explorer site:DM-Scranton --types prefix,application   # any type, custom objects included
manage.py graph_explorer application:ERP --layers references           # what a custom object depends on
manage.py graph_explorer dcim.site:10                                  # any object by its key
manage.py graph_explorer --failure circuit:KKDG4923 circuit:1002840283  # failure of several objects
manage.py graph_explorer --path ncsu117-distswitch1 ncsu128-distswitch1  # paths between two objects
manage.py graph_explorer --path --all-paths --hops 10 A B              # every path within 10 hops
manage.py graph_explorer --relations dmi01-scranton-rtr01              # direct relations
manage.py graph_explorer --spof --site DM-Scranton                     # single points of failure
manage.py graph_explorer_inventory                                     # what the data contains, per layer
manage.py seed_graph_explorer_demo                                     # add the demo objects (idempotent)
```

A bare name is a device. Other objects take a prefix: `panel:`, `feed:`, `circuit:` (circuit ID), `network:` (provider network), `cable:` (cable ID), `cluster:`, `vm:`, `tunnel:`, `l2vpn:`, `vlan:` (VLAN ID). Any other type works as `<type>:<name>`, with the same type names as `--types`: the object is found by `name`, else by `slug` (`devicetype:isr1111`), else by ID. `<app_label.model>:<id>` names any object by its graph key.

## Use it from Python

In `manage.py nbshell`, a script or a custom check:

```python
from dcim.models import Device
from netbox_graph_explorer.impact import Direction, Explorer, Limits, resolve_types
from netbox_graph_explorer.simulation import simulate_failure

explorer = Explorer()                       # builds the graph once
router = Device.objects.get(name="dmi01-scranton-rtr01")

impact = explorer.change_impact(router, Limits(max_depth=3, target_models=resolve_types(["tunnel"])))
for item in impact.dependents:
    print(item.hops, item.asset.name, [step.asset.name for step in item.path])

vms = explorer.dependencies_of(router, Direction.DOWNSTREAM, Limits(target_models=resolve_types(["vm"])))
paths = explorer.paths_between(router, Device.objects.get(name="dmi01-akron-rtr01"), shortest_only=False)
report = simulate_failure([router], explorer.graph)   # reuse the same graph
```

Reuse one `Explorer` for several questions: the graph is built only once.

## Configuration

```python
PLUGINS = ["netbox_graph_explorer"]

PLUGINS_CONFIG = {
    "netbox_graph_explorer": {
        "root_roles": ["core-switch"],
        "root_provider_networks": True,
        "root_circuit_types": ["internet"],
        "role_tiers": ["core-switch", "router", "distribution-switch", "tor-switch", "access-switch"],
        "reference_excluded_models": ["extras.journalentry", "extras.imageattachment"],
        "default_max_results": 200,
        "graph_max_age": 3600,
        "graph_max_changes": 500,
        "spof_interval": 60,
    },
}
```

| Setting | Default | Meaning |
|---------|---------|---------|
| `root_roles` | `["core-switch"]` | Device role slugs that traffic must reach |
| `root_provider_networks` | `True` | Provider networks are roots |
| `root_circuit_types` | `["internet"]` | Circuit type slugs that lead to an unmodeled network, so they are roots |
| `role_tiers` | see above | Fallback for a site that reaches no root: its devices of the first role found in this list become roots |
| `reference_excluded_models` | journal entries, image attachments | Model labels left out of the references layer. Add shared models that link too much for your use, for example `"extras.tag"` or `"tenancy.tenant"` |
| `default_max_results` | `200` | Results kept when a page, the API or the command gives no max results; 0 or `None` means no limit |
| `graph_max_age` | `3600` | Seconds after which a process builds its graph again, to catch the changes that the change log misses |
| `graph_max_changes` | `500` | More change log entries than this at once build the graph again, instead of applying them one by one |
| `spof_interval` | `60` | Minutes between two runs of the single points of failure job |

## Installation

The plugin needs NetBox 4.7 and `networkx`.

```bash
source /opt/netbox/venv/bin/activate
pip install -e /path/to/netbox-graph-explorer
```

Add the plugin to `PLUGINS` in `configuration.py` and restart NetBox. There is no migration: the plugin has no model.

The local development environment (NetBox from source, PostgreSQL and Redis in Docker, demo data) is described in [dev/README.md](dev/README.md).

## Demo data

The NetBox demo data has cables, circuits and power outlets, but no tunnel, no L2VPN, no cabled power feed, no cluster host and no object custom field. `seed_graph_explorer_demo` adds a small, realistic set on top of it, tagged `graph-explorer-demo`, and can run again without creating anything twice:

| Layer | Added objects |
|-------|---------------|
| Power | A and B feeds (`Panel 1`, `Panel 2`) for both campus core switches; `Scranton Utility Panel` and `Scranton Feed A` for the Scranton PDU |
| Virtualization | Two hosts `dmi01-scranton-esx01` and `esx02` cabled to the switch and the PDU, cluster `DM-Scranton-vSphere`, 4 VMs (`dm-erp01` pinned to `esx01`) with an interface and an IP each |
| VPN | Tunnel `DMVPN-DM`: hub `dmi01-scranton-rtr01`, 12 spokes; peer tunnel `Stamford-Yonkers`; tunnel and outside IP addresses |
| L2VPN | VPLS `DM-Voice` on the voice VLAN 200 of Scranton, Stamford and Nashua, carried by the router-to-switch link |
| Contacts | Existing Dunder-Mifflin contacts on the hub router, the cluster and the tunnel; `NCSU Network Operations` on the core switches and the dark fibers; `Level 3 NOC` on the MPLS circuits |
| Custom field | `wan_hub`, an object custom field to a device, set on every branch router |
| Journal | One entry on the hub router |
| Custom objects | When `netbox-custom-objects` is installed: the type `application` with one field of each kind (`site` object, `servers` multi-object, `frontend` polymorphic object, `backends` polymorphic multi-object), and two applications, `ERP` on the Scranton VMs and `Voice` on the hub router and the voice VLAN |

## Tests

```bash
cd /path/to/netbox/netbox
python manage.py test netbox_graph_explorer --keepdb
```

52 tests cover relation discovery (the four patterns, generic keys found from the metadata, hidden reverse fields), redundancy (a dual-homed switch survives one core and one uplink), change impact (redundancy ignored, paths kept), the references layer (tags, device types, object custom fields, generic keys, excluded models), the parts of a result, the filters (max depth, max results with the cut flag, target types that keep the path objects in the graph, layers), type names, paths (direction and links), hub, spoke and peer tunnels, A and B power feeds, the Impact tab on any model, the graph cache (one build, a logged create, update, tag change and delete applied in place, a logged cable that rebuilds the curated layers, an unlogged change that waits for the next build), the default max results, the single points of failure job and its permission, the explorer with any source, the API, and permissions (no view permission, hidden objects).

3 of these tests need `netbox-custom-objects`: they build a custom object type with the four kinds of object fields and check the change impact and the direct relations through each kind. Without the plugin, they are skipped.

## Permissions

The analyses run on all NetBox data, so the answer is correct. Every page and endpoint then shows only the objects the user may view, with NetBox object permissions (`restrict(user, "view")`). A path step that the user may not view is shown as a hidden object, so the path keeps its length. The tabs need the view permission of their model; the plugin pages need `dcim.view_device`.

## Limits of this PoC

This plugin is a proof of concept. It shows that NetBox already holds enough data to answer "what does a change on this asset impact", and how the answer could look. It is not ready for production. Know these limits before you use an answer.

**The answer is only as good as the model.**

- A dependency that NetBox does not hold does not exist for the plugin: BGP sessions, IGP adjacencies, MPLS LSPs, the underlay path of an overlay, application dependencies between VMs. The DMVPN tunnel rides on the Internet circuits, but nothing in NetBox says so.
- The physical layer comes from traced cable paths. An incomplete path, an uncabled device or a missing patch panel changes the answer. A device with no cabled power port is assumed always powered.
- LAGs, virtual chassis and FHRP groups are references, not redundancy: the failure simulation ignores them. Wireless links, virtual circuits and front-to-rear port mappings inside a device are not followed beyond what the cable path already holds.
- The physical layer is drawn between devices, not between interfaces. Interfaces come from the references layer: an interface depends on its device and its cable, and an IP on its interface.

**"The holder depends on what it references" is a rule of thumb.**

- It is right for most fields: a device and its site, type, role, tenant and tags; a prefix and its scope; an application and its servers. It is wrong for some: a virtual chassis depends on its master device, and the master depends on its virtual chassis; a config context depends on the sites it applies to, when the devices of those sites depend on the config context. The curated layers fix the direction only for cables, power, clusters and tunnels.
- Shared objects make long answers. A change on a tag, a tenant, a role or a device type reaches every object that uses it, and everything behind those objects. That is correct for change impact, but it can be thousands of rows. Use the type, layer and depth filters, or add the model to `reference_excluded_models`.
- An answer through references can be surprising. The 12 branch routers name the hub router in their `wan_hub` custom field, so a change on the hub reaches the branches, their switches and their circuits. The data says so; the plugin cannot know whether `wan_hub` is a real dependency or a note.
- Contacts stay in the context layer: they are notified, never traversed.

**The orientation is a design choice.**

- Roots come from the configuration. A wrong root gives wrong directions on the cables, so wrong impacts and wrong failures.
- A cable between two objects at the same distance from every root (a link between two peers) gets no direction, so neither end depends on the other.
- A change can loop back: a branch router depends on its MPLS circuit, and the circuit also depends on the router through the Internet root. Both directions are true from the network point of view, but they make "depends on" lists longer than a human would write.

**Exposure is not outage.**

- Change impact lists every dependent asset. Whether it breaks depends on redundancy (the failure simulation covers cabling, power, clusters and tunnels) and on things the plugin cannot see: protocol timers, application failover, maintenance windows.
- The failure simulation has simple rules: a cluster survives while one host is up, whatever its capacity; an L2VPN is down below two terminations; a degraded circuit is only a notice.

**Scale and freshness.**

- The graph is built once per process and updated from the change log. Each web worker keeps its own copy, and a change on a curated object rebuilds the curated layers: see [At a larger scale](#at-a-larger-scale). Changes that NetBox does not log wait for the next full build (`graph_max_age`).
- The graph view draws every object of the answer. Beyond a few hundred cards it becomes slow and hard to read; use the filters.
- The single points of failure run in a background job, one simulation per candidate. The page shows a result up to `spof_interval` minutes old, and needs a running `rqworker`.
- The graph has no time and no branch: it cannot tell the impact of a planned change in a `netbox-branching` branch, as Infrahub does.

**Engineering shortcuts.**

- Only NetBox 4.7 is tested, with the demo data. `get_default_template()` and the `_path` and `_site` cached fields are NetBox internals, not the public plugin API.
- Only `netbox-custom-objects` 1.0.0 is tested. The polymorphic multi-object fields of custom objects are read from the plugin link tables (`source`, `content_type_id`, `object_id` columns, table named `custom_objects_<id>_<field>`), an internal of that plugin. Custom object pages get no plugin tab.
- The type of a custom object is named after its type (`application`), but its graph key uses the generated model name (`netbox_custom_objects.table3model:1`).
- The Dependency explorer lists only the curated assets in its selects. Any other object needs its key in the URL; on a large instance, the selects need a search API instead.
- The tabs are registered once, when NetBox starts. A model added later (a new plugin) needs a restart.

[DEMO.md](DEMO.md#limits-and-next-steps) lists the next steps.

## Code layout

```text
netbox_graph_explorer/
  graph.py          build_graph(): the five curated layers, node and edge attributes, describe(), contacts to notify
  references.py     add_references_layer(): every other stored link, of every model
  relations.py      discover_relations(), EDGE_CLASSES (impact or context), LINK_MODELS, ignored models
  impact.py         dependency graph, Limits, change impact, Dependencies mode, Path mode
  cache.py          the graph of the process, updated from the change log
  simulation.py     failure simulation, roots, single points of failure
  jobs.py           the single points of failure background job
  permissions.py    filters every answer by the objects the user may view
  forms.py          filters of the Impact tab and the explorer, What if form
  views.py          tabs, explorer, What if and SPOF pages
  api/              REST endpoints
  management/       graph_explorer, graph_explorer_inventory, seed_graph_explorer_demo
  templates/, static/   pages, graph script, Cytoscape.js
  tests/
docs/               draw.io SVG diagrams
dev/                local environment: docker-compose.yml, configuration.py, README.md
```
