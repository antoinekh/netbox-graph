# Performance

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
| Search field of the explorer or What if (NetBox search index) | 15 to 21 ms | 5 to 9 |
| A logged change applied to the graph: one object, or the curated layers again | 40 ms, or 0.5 to 1 s | a few, or 97 |
| Single points of failure (background job, one simulation per candidate) | 0.8 s | 114 |

The first request of a new process also loads the NetBox URL configuration and the GraphQL schema, about 10 s, whatever the plugin does.

What this means:

- **The build is the cost, the query is not.** So the graph is built once per process and updated from the change log. Max depth and max results save little computation; they keep the answer small: fewer rows, fewer names to load, a lighter JSON response, and a graph the browser can draw.
- **The references layer is most of the build.** It reads every relation of every model, with one query per model or per field; the cost grows with the number of rows.
- **On a large network, max depth also bounds the search.** Without it, a change impact visits the whole connected part of the graph below the source.
- **The single points of failure run in a background job**, because their cost grows with the number of candidates. The page shows the last result.

## At a larger scale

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
