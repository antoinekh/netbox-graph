# Performance

Measured on the demo data (74 devices, 184 VMs, 6,936 graph nodes), NetBox 4.7.5 from source, PostgreSQL 16 on the same machine, Python 3.13, rustworkx 0.18.1, `DEBUG` on, warm process, median of 5 runs:

| Step | Time | SQL queries |
|------|------|-------------|
| `build_graph()`, the five curated layers (450 nodes) | 90 ms | 39 |
| `add_references_layer()` (6,936 nodes, 11,451 edges) | 150 ms | 138 |
| `dependency_graph()` and roots | 11 ms | 0 |
| `Explorer()`: all of the above, once per process | 255 ms | 177 |
| A page that reuses the graph: change log check | 1 ms | 1 |
| Change impact of the hub router, a site or a tag (default 200 results) | 6 to 9 ms | 0, plus one per shown type the first time |
| Path mode between two devices, up to 10 paths | 0.1 to 8 ms | 0, plus one per shown type the first time |
| `Topology` of the failure simulation, once per graph | 3 ms | 0 |
| What if: failure of the hub router | 0.4 ms | 0 |
| Search field of the explorer or What if (NetBox search index) | 22 to 33 ms | 6 to 11 |
| A logged change applied to the graph: one object, or the curated layers again | 9 ms, or 0.16 s | 9, or 45 |
| Direct relations of the hub router, for the Dependencies tab | 70 ms | 53 |
| Single points of failure (background job, one simulation per candidate), the graph being built | 20 ms | 3 |

The first request of a new process also loads the NetBox URL configuration and the GraphQL schema, about 10 s, whatever the plugin does.

What this means:

- **The build is the cost, the query is not.** So the graph is built once per process and updated from the change log.
- **Max results bounds the search.** The search stops one hop after it holds enough results, and loads the names of the kept results only. A change on a shared object (a tag, a site, a device type) stays fast on a large instance. Max depth bounds it too.
- **The references layer is most of the build.** It reads every relation of every model, with one query per model or per field; the cost grows with the number of rows.
- **No layer runs one query per object.** The number of queries depends on the installed models only, and a test checks it. The rows that a network has most of (ports, cables, circuit terminations) are read as columns, not as model instances.
- **A failure simulation visits only what is near the failure.** `Topology` reads the graph once; a simulation then starts from the failed objects, and looks for a root only from their neighbours.
- **The single points of failure run in a background job**, because their cost grows with the number of candidates. The page shows the last result.

## At a larger scale

20 and 100 copies of the demo graph, built in memory, so the database reads come on top. The networkx columns are the previous version of the plugin, on networkx 3.7; the rustworkx columns are this version, on rustworkx 0.18.1. Median of 3 runs:

| Step | ×20 networkx | ×20 rustworkx | ×100 networkx | ×100 rustworkx |
|------|--------------|---------------|---------------|----------------|
| Objects, relations | 138,700, 229,000 | 138,700, 229,000 | 693,500, 1.1 million | 693,500, 1.1 million |
| `dependency_graph()` | 2.0 s | 0.43 s | 22 s | 3.4 s |
| One undirected view (`linked`, `referenced`, `everything`) | 0.4 to 0.8 s | 0.06 to 0.11 s | 2.0 to 6.9 s | 0.33 to 0.72 s |
| `Topology` | 0.37 s | 0.09 s | 1.9 s | 0.46 s |
| Single points of failure | 0.77 s | 0.26 s | 3.7 s | 1.5 s |
| Change impact, 200 results or no limit | 9 to 13 ms | 9 to 14 ms | 9 to 14 ms | 9 to 15 ms |
| Path mode, 10 paths | 0.3 to 2.1 ms | 0.3 to 2.3 ms | 0.4 to 2.4 ms | 0.4 to 2.6 ms |
| Memory of the graph, the dependency graph, the views and `Topology` | 641 MiB | 180 MiB | 3.1 GiB | 0.8 GiB |

Why the build stays linear:

- **rustworkx keeps the nodes and edges in Rust.** Python keeps only the key of each node and the attribute dicts, which the graph and its views share.
- **An analysis reads the edges once.** `edges_by_layer()` groups them by layer in one pass.
- **The cabling orientation walks only the part of the network that each root reaches,** with no copy of the graph per root.
- **The views keep the node indices of the graph,** so an edge is copied without its keys.
- **The cycle collector of Python pauses during a large build.** The graph holds no reference cycle, but each full collection scans all of it again: at ×100, that took more than half of the time.

The full measurements, with the first rustworkx port and the memory of each part, are in [rustworkx.md](rustworkx.md).

With the build done once per process, the queries stay fast at ×100. What remains:

- **Each process keeps its own graph.** NetBox runs several web workers, each with its own copy: at ×100, about 0.8 GiB each, and one build per worker after each restart. The next step is one shared graph process.
- **A curated change rebuilds the curated layers.** At ×100 that takes tens of seconds after each cable or interface change, most of it database reads. The next step is to update the cable orientation and the power paths in place.
- **A change on a shared object** (a site, a device type, a tag) can reach hundreds of thousands of objects: the default of 200 results keeps the page usable.

## Does it use a graph database?

No. NetBox keeps its data in plain PostgreSQL tables. The plugin reads them with the Django ORM and keeps the graph in memory with rustworkx, built once per process and updated from the change log. It does not use [Apache AGE](https://age.apache.org/) or another graph database, for this PoC:

- **The graph is small.** The demo has 6,936 nodes and 11,451 edges, and a change impact takes about 10 ms. The cost is the build, not the query.
- **A graph database does not remove the build.** NetBox writes to its own tables, so the plugin must copy every object and relation into the graph store and keep the copy in sync. That is the same work as the in-memory graph, plus a second store to keep correct.
- **It changes the database.** AGE is a PostgreSQL extension that needs a privileged user, and many managed PostgreSQL services do not offer it.
- **The rules are Python.** Cable orientation from the roots, tunnel roles and redundancy stay in Python with or without a graph store.

A graph store starts to pay off with hundreds of thousands of objects, with traversals that users write themselves in openCypher, or with a graph that follows `netbox-branching` branches or keeps a history, as Infrahub does.
