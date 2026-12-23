# How the graph is built, kept up to date and queried

![Graph lifecycle: build from the database, derive views, query with rustworkx, filter by permission](graph-lifecycle.drawio.svg)

## 1. Build: `graph.build_graph()` and `references.add_references_layer()`

Each process builds the graph once, on first use, then keeps it up to date (see [Kept up to date from the change log](#kept-up-to-date-from-the-change-log)). There is no plugin table. The build reads NetBox through the Django ORM, layer by layer. The five curated layers come first, in one `REPEATABLE READ` transaction: all their queries see the same state of the database, so an object that someone creates or deletes during the build cannot leave a link without its end. Each layer has its own rules:

| Step | What it reads | Nodes | Edges, from supplier to dependent | Queries on the demo |
|------|---------------|-------|-----------------------------------|---------------------|
| Devices and circuits | `Device` with role and site, `CircuitTermination` for the circuit sites, `Circuit`, `ProviderNetwork` | every device, circuit and provider network | none | 7 |
| Physical | every `CablePath` that is not a power path; each element of `CablePath.path` is resolved to its owner (the device of an interface or a port, the circuit of a termination) | none | one edge per cable, or per circuit hop, between two owners | 7 |
| Power | `PowerPanel`, `PowerFeed`, the `CablePath` of each cabled `PowerPort`, and the last hop of every path resolved in bulk | panels, feeds | panel to feed; feed or PDU to device | 7 |
| Virtualization | `Device.cluster`, `VirtualMachine.cluster`, `VirtualMachine.device` | clusters, VMs | host to cluster, cluster to VM, host to pinned VM | 2 |
| Services | `TunnelTermination`, `L2VPNTermination`, tagged and untagged VLANs of the terminated VLANs, `IPAddress.assigned_object` | interfaces that a service uses, tunnels, L2VPNs, VLANs, IPs | device to interface, interface to tunnel, L2VPN, VLAN or IP, VLAN to L2VPN | 11 |
| Context | sites with devices, `ContactAssignment` | sites, contacts | site to device, contact to object | 2 |
| References | every other stored link, see [the references layer](#the-references-layer-every-other-relation) | every object that holds or receives a link | from the referenced object to the holder | 138 |

The number of queries depends on the installed models, not on the number of objects. A relation that a page or a layer needs for many objects is read with `prefetch_related()` or with the `FETCH_PEERS` fetch mode of Django 6.1, which loads it for all of them at once.

The curated layers give 450 nodes and 558 edges on the demo data. With the references layer, the `KeyedGraph` (a rustworkx `PyDiGraph` that allows parallel edges) has 6,936 nodes and 11,451 edges, built in about 0.25 s with 177 SQL queries.

A node key is `<app_label>.<model>:<pk>`, so any NetBox object maps to one node and back. rustworkx names a node by an integer index, so `keyed.py` keeps the map between both; every function of the plugin uses the key. Node and edge data are dicts, shared by the graph and its views. The curated layers load each object, so their nodes carry a name and a URL. The references layer reads only keys (`values_list`), so its nodes get their name and URL from `describe()` when an answer shows them, with one query per type. Loading all 6,936 names would take 0.4 s, more than the whole build, because of `__str__()` and `get_absolute_url()`.

Each edge has a `layer` and a `relation`; a cable edge also has its `cables`. In a curated layer, `relation` is the NetBox model that holds the link (`cable`, `power outlet`, `tunnel termination`). In the references layer, it is the field name (`scope`, `device_type`, `wan_hub`, `servers`). The UI shows it as the relationship name, with spaces for underscores (`device type`). `edge_class` comes from the single mapping `EDGE_CLASSES` in `relations.py`. `cables` lets a simulation cut one cable.

## The references layer: every other relation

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

## 2. Derive views of the same graph

| View | Type | Content | Used by |
|------|------|---------|---------|
| `physical_graph()` | undirected, parallel edges allowed | devices, circuits, provider networks and the cabling | roots, failure simulation, SPOF |
| `find_roots()` | set of node keys | devices of the root roles, provider networks, circuits of the root types, and the highest-tier devices of a site that reaches no root | dependency graph, failure simulation |
| `dependency_graph()` | directed, one edge between two objects; an edge A to B means "B depends on A" | power, virtualization and services edges as they are; cables oriented away from the roots; hub-to-spoke and peer-to-peer tunnel edges; then every reference, unless a curated edge already links the same two objects | change impact, Dependencies mode, Path mode |
| `Explorer.linked`, `Explorer.referenced`, `Explorer.everything` | undirected, one edge between two objects, a curated edge before a reference | the curated links; then with the references; then with the context layer too | Dependencies mode "connected in any way" (`referenced`), Path mode when there is no dependency path |

A cable has no direction, so `dependency_graph()` gives it one. For each root, a breadth-first search measures the distance of every object without crossing another root. On each cable, the end that is farther from a root depends on the end that is nearer. A branch router therefore depends on both of its upstream circuits, and nothing depends "back" through the MPLS cloud. Cabling that reaches no root gets both directions.

![The dependency layers on the Scranton chain of the demo data](dependency-layers.drawio.svg)

## 3. Query with rustworkx

| Question | Algorithm | Where |
|----------|-----------|-------|
| Change impact (what a change on A impacts) | A breadth-first search, one hop at a time, on the dependency graph, through the edges of the chosen layers only, that keeps the first path to each object. Each hop keeps the target types and hides the parts of a result. The search stops at max depth, or as soon as it holds more results than max results, so only the closest objects and their paths get a name. | `Explorer.change_impact()` |
| Depends on (what A needs) | The same search against the direction of the edges, with no copy | `Explorer.change_impact()` |
| Dependencies mode | The same search, downstream, upstream or on `Explorer.referenced` (any direction) | `Explorer.dependencies_of()` |
| Path mode | `keyed.shortest_simple_paths()`, Yen's algorithm in Python, shortest first, because rustworkx 0.18 has no such function, on the dependency graph in both directions, then on `linked`, then on `referenced`, then on `everything`; stop at max depth and max paths. A shared tag or device type links two objects in 2 hops, so the curated links come first. | `Explorer.paths_between()` |
| Failure simulation | `Topology` reads once per graph what the rules need: the cabling, the roots and what reaches them, the power inputs, the cluster hosts, the interfaces, VLANs and terminations. A simulation then starts from the failed objects. Power: a node goes dark when all its inputs are dark or cut, checked only for the consumers of a dark node or a cut cable. Reachability: a breadth-first search from the neighbours of the failed nodes and cut cables, which skips them and stops at the first root it meets. Then the virtualization, services and contact rules, for the neighbours of what is down. | `Simulation.run()` |
| Single points of failure | rustworkx `articulation_points()` and `bridges()` on the simple physical graph, plus every power object; one failure simulation per candidate, on one `Topology` | `single_points_of_failure()` |

Every answer then goes through `permissions.py` before it reaches the HTML page, the JSON response or the command output.

## Kept up to date from the change log

`cache.GRAPH` holds the graph of the process. Every page and API endpoint of the plugin uses it; the command line and the background job build their own.

- **Built once.** The first use builds the graph and notes the last entry of the NetBox change log (`core.ObjectChange`).
- **Updated before each use.** One query reads the change log entries made since then, by any web or background worker: the change log is the event stream that every process shares. A NetBox signal fires only in the process that makes the change, so it cannot update the other workers.
- **Late commits are not lost.** A transaction gets its change log key when it writes, and other processes see it when it commits, so a lower key can appear after a higher one. The cache keeps the keys it has not seen below the last one, and reads them again with the next query. A build also notes the recent keys that are not visible yet. The graph reads the current state of each changed object, so the order of the changes does not matter.
- **A changed object** gets its references read again (its fields, its tags, its custom fields, the links of custom objects), and its dependency edges derived again. A deleted object leaves the graph. A changed object keeps its last name, marked stale, and gets its name loaded again when it is shown: each node has a name state (key only, named, stale, missing).
- **A change that can move a curated rule** (a device, a cable, a port, a power object, a circuit, an IP address, a VLAN, a VM, a cluster, a tunnel, a contact...) builds the five curated layers again and keeps the references layer: about 0.16 s on the demo.
- **A full build** happens after more than `graph_max_changes` changes at once (500), after a change to a custom field or a custom object type, and when the graph is older than `graph_max_age` (one hour). The age limit catches the changes that NetBox does not log: a script in `nbshell`, a bulk `QuerySet.update()`, a database restore.
- **One rule decides** (`choose_update()` in `cache.py`): nothing to do, read the references again, rebuild the curated layers, or build the whole graph.
- **The explorer is the only writer of its graph.** After the build, `Explorer.apply()` is the only change. A change that fails halfway drops the graph, and the next request builds a new one.
- **One request at a time per process** uses the graph, because an update changes it in place. A query takes a few milliseconds, so the wait is short.

On the demo, a page that reuses the graph spends 1 ms and 1 query to check the change log, against 0.25 s and 177 queries for a build.
