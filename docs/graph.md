# How the graph is built, kept up to date and queried

![Graph lifecycle: build from the database, derive views, query with networkx, filter by permission](graph-lifecycle.drawio.svg)

## 1. Build: `graph.build_graph()` and `references.add_references_layer()`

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
| `physical_graph()` | `MultiGraph`, undirected | devices, circuits, provider networks and the cabling | roots, failure simulation, SPOF |
| `find_roots()` | set of node keys | devices of the root roles, provider networks, circuits of the root types, and the highest-tier devices of a site that reaches no root | dependency graph, failure simulation |
| `dependency_graph()` | `DiGraph`, an edge A to B means "B depends on A" | power, virtualization and services edges as they are; cables oriented away from the roots; hub-to-spoke and peer-to-peer tunnel edges; then every reference, unless a curated edge already links the same two objects | change impact, Dependencies mode, Path mode |
| `Explorer.linked`, `Explorer.referenced`, `Explorer.everything` | `Graph`, undirected | the curated links; then with the references; then with the context layer too | Dependencies mode "connected in any way" (`referenced`), Path mode when there is no dependency path |

A cable has no direction, so `dependency_graph()` gives it one. For each root, a breadth-first search measures the distance of every object without crossing another root. On each cable, the end that is farther from a root depends on the end that is nearer. A branch router therefore depends on both of its upstream circuits, and nothing depends "back" through the MPLS cloud. Cabling that reaches no root gets both directions.

![The dependency layers on the Scranton chain of the demo data](dependency-layers.drawio.svg)

## 3. Query with networkx

| Question | Algorithm | Where |
|----------|-----------|-------|
| Change impact (what a change on A impacts) | `nx.single_source_shortest_path(dependency_graph, A, cutoff=max_depth)`: a breadth-first search that keeps the shortest path to each object, on an `nx.subgraph_view()` of the chosen layers. Then keep the target types, hide the parts of a result, sort by hops, cut at max results. | `Explorer.change_impact()` |
| Depends on (what A needs) | The same search on `dependency_graph.reverse(copy=False)`, a reversed view with no copy | `Explorer.change_impact()` |
| Dependencies mode | The same search, downstream, upstream or on `Explorer.referenced` (any direction) | `Explorer.dependencies_of()` |
| Path mode | `nx.shortest_simple_paths()` (Yen's algorithm, shortest first) on the dependency graph in both directions, then on `linked`, then on `referenced`, then on `everything`; stop at max depth and max paths. A shared tag or device type links two objects in 2 hops, so the curated links come first. | `Explorer.paths_between()` |
| Failure simulation | Power: a fixpoint over the power edges (a node goes dark when all its inputs are dark or cut). Reachability: `nx.node_connected_component()` of the roots before and after removing the failed nodes and cables. Then the virtualization, services and contact rules. | `Simulation.run()` |
| Single points of failure | `nx.articulation_points()` and `nx.bridges()` on the simple physical graph, plus every power object; one failure simulation per candidate | `single_points_of_failure()` |

Every answer then goes through `permissions.py` before it reaches the HTML page, the JSON response or the command output.

## Kept up to date from the change log

`cache.GRAPH` holds the graph of the process. Every page and API endpoint of the plugin uses it; the command line and the background job build their own.

- **Built once.** The first use builds the graph and notes the last entry of the NetBox change log (`core.ObjectChange`).
- **Updated before each use.** One query reads the change log entries made since then, by any web or background worker: the change log is the event stream that every process shares. A NetBox signal fires only in the process that makes the change, so it cannot update the other workers.
- **A changed object** gets its references read again (its fields, its tags, its custom fields, the links of custom objects), and its dependency edges derived again. A deleted object leaves the graph. A renamed object gets its name loaded again when it is shown.
- **A change that can move a curated rule** (a device, a cable, a port, a power object, a circuit, an IP address, a VLAN, a VM, a cluster, a tunnel, a contact...) builds the five curated layers again and keeps the references layer: 0.5 to 1 s on the demo.
- **A full build** happens after more than `graph_max_changes` changes at once (500), after a change to a custom field or a custom object type, and when the graph is older than `graph_max_age` (one hour). The age limit catches the changes that NetBox does not log: a script in `nbshell`, a bulk `QuerySet.update()`, a database restore.
- **One request at a time per process** uses the graph, because an update changes it in place. A query takes a few milliseconds, so the wait is short.

On the demo, a page that reuses the graph spends 29 ms and 1 query on it, against 0.8 s and 235 queries for a build.
