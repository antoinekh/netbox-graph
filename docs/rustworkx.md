# From networkx to rustworkx: measured results

The plugin kept its graph in networkx 3.7 up to commit `9d4a980`. It now keeps it in rustworkx 0.18.1. This page keeps the measurements that led to the change, in three columns:

- **networkx**: the plugin at commit `9d4a980`.
- **First port**: the same code on rustworkx, through `keyed.py`, with no other change.
- **rustworkx**: the first port, plus four changes to the plugin code (see [What made it faster](#what-made-it-faster)).

## Method

- NetBox 4.7.5 from source, Python 3.13, the demo data (74 devices, 184 VMs, 6,935 graph nodes, 11,419 edges), `DEBUG` on, warm process.
- The demo steps read the database. Each value is the median of 5 runs in each of 3 processes.
- The scale steps use 20 and 100 disjoint copies of the demo graph, built in memory, so the database reads come on top. Each value is the median of 3 runs.
- Memory is the growth of the resident set size (RSS) of the process, after a full garbage collection, for the graph, the dependency graph, the three undirected views and `Topology`.
- The script calls only the public functions of the plugin, so the same script runs on both libraries.

## Demo data

| Step | networkx | First port | rustworkx | SQL queries |
|------|----------|------------|-----------|-------------|
| `build_graph()`, the curated layers | 214 ms | 196 ms | 202 ms | 97 |
| `add_references_layer()` | 267 ms | 227 ms | 234 ms | 140 |
| `dependency_graph()` | 88 ms | 39 ms | 17 ms | 0 |
| `Explorer()`: all of the above | 562 ms | 519 ms | 443 ms | 235 |
| Change impact of the hub router, a site or a tag | 8 to 12 ms | 9 to 14 ms | 9 to 14 ms | 1 or more |
| Path mode between two routers, 1 or 10 paths | 0.3 to 2.1 ms | 0.3 to 2.3 ms | 0.3 to 2.3 ms | 1 |
| One undirected view (`linked`, `referenced`, `everything`) | 19 to 31 ms | 6 to 15 ms | 4 to 6 ms | 0 |
| `Topology` | 27 ms | 16 ms | 6 ms | 0 |
| What if: failure of the hub router | 1.0 ms | 0.9 ms | 0.8 ms | 0 |
| Single points of failure | 58 ms | 38 ms | 24 ms | 3 |
| A logged change to one device: references only | 12 ms | 12 ms | 12 ms | a few |
| A logged change to one device: the curated layers again | 373 ms | 297 ms | 262 ms | 97 |

At the size of the demo, the database reads take most of the build time. The library changes little for the user.

## 20 copies (138,700 nodes, 229,000 edges)

| Step | networkx | First port | rustworkx |
|------|----------|------------|-----------|
| `dependency_graph()` | 2.0 s | 0.94 s | 0.43 s |
| Undirected view `linked` | 380 ms | 152 ms | 56 ms |
| Undirected view `referenced` | 800 ms | 806 ms | 112 ms |
| Undirected view `everything` | 820 ms | 782 ms | 109 ms |
| `Topology` | 369 ms | 304 ms | 85 ms |
| Single points of failure | 767 ms | 614 ms | 259 ms |
| Change impact, 200 results or no limit | 9 to 13 ms | 9 to 14 ms | 9 to 14 ms |
| Path mode, 10 paths | 0.3 to 2.1 ms | 0.4 to 2.4 ms | 0.3 to 2.3 ms |
| What if: failure of the hub router | 1 ms | 1 ms | 1 ms |
| **Memory** | **641 MiB** | **191 MiB** | **180 MiB** |

## 100 copies (693,500 nodes, 1.1 million edges)

| Step | networkx | First port | rustworkx |
|------|----------|------------|-----------|
| `dependency_graph()` | 22.0 s | 9.2 s | 3.4 s |
| Undirected view `linked` | 2.0 s | 1.0 s | 0.33 s |
| Undirected view `referenced` | 6.9 s | 5.1 s | 0.71 s |
| Undirected view `everything` | 6.8 s | 5.2 s | 0.72 s |
| `Topology` | 1.87 s | 1.53 s | 0.46 s |
| Single points of failure | 3.7 s | 2.9 s | 1.5 s |
| Change impact, 200 results or no limit | 9 to 14 ms | 9 to 14 ms | 9 to 15 ms |
| Path mode, 10 paths | 0.4 to 2.4 ms | 0.4 to 2.6 ms | 0.4 to 2.6 ms |
| What if: failure of the hub router | 1 ms | 1 ms | 1 ms |
| **Memory** | **3,169 MiB** | **891 MiB** | **802 MiB** |

Memory by part:

| Part | ×20 networkx | ×20 rustworkx | ×100 networkx | ×100 rustworkx |
|------|--------------|---------------|---------------|----------------|
| Graph | 224 MiB | 111 MiB | 1,117 MiB | 542 MiB |
| Dependency graph | 132 MiB | 30 MiB | 649 MiB | 121 MiB |
| Undirected views and `Topology` | 285 MiB | 38 MiB | 1,403 MiB | 138 MiB |

The dependency graph of the first port took less memory (27 MiB at ×20, 79 MiB at ×100). It now keeps the index table of the full graph, which makes it faster to build.

## What made it faster

The first port shows that most of the cost was in the plugin code, not in the graph library:

1. **An analysis reads the edges once.** `dependency_graph()` read every edge once per layer, 6 times; `Topology` 4 times; the single points of failure 5 times. `edges_by_layer()` groups them by layer in one pass.
2. **The cabling orientation grows with the network, not with its square.** It copied the cabling graph and read every cable once per root. It now walks only the part of the network that each root reaches.
3. **The views keep the node indices of the graph.** The undirected views and the dependency graph copy the edges as indices, with no key lookup and no Python call per node.
4. **The cycle collector of Python pauses during a large build.** The graph holds no reference cycle, but each full collection scans all of it again. At ×100, the collector took more than half of the time: `Topology` took 1.8 s with it and 0.45 s without it. Reference counting still frees the memory meanwhile.

## Same answers

On the full demo data, both libraries give the same answers:

- the 11,419 graph edges and the 11,036 dependency edges;
- the edges of the three undirected views;
- the change impact of 96 objects: results, hops, contacts and limited counts;
- 72 failure simulations, with the state and the reason of each impacted object;
- the 46 single points of failure;
- 60 path searches, with the kind and the length of each path.

Five drawings show a different object, at the same distance. rustworkx does not give the neighbours of a node in insertion order, so a search can find another path of the same length. Three PDUs show a different interface, and the failure of two core switches links a contact to another device of the same site.

## Yen's algorithm

rustworkx 0.18 has no k shortest simple paths, so `keyed.shortest_simple_paths()` is Yen's algorithm in Python, as networkx also does. It takes 0.3 to 2.6 ms for 10 paths, at every size measured.

- Issue [Qiskit/rustworkx#671](https://github.com/Qiskit/rustworkx/issues/671), "Add `shortest_simple_paths`", has been open since 2023 with an assignee but no work.
- Pull request [Qiskit/rustworkx#1363](https://github.com/Qiskit/rustworkx/pull/1363) adds Yen's algorithm to the Rust core only, with no Python function. It has had no change from its author since early 2025.

When rustworkx has such a function, it can replace `shortest_simple_paths()` and `_shortest_path()` in `keyed.py`.

## Other libraries

| Library | Licence | k shortest paths | Why not |
|---------|---------|------------------|---------|
| python-igraph 1.0 | GPL-2.0 | Yes | The plugin is MIT. A deleted node changes the index of every later node, which breaks the updates from the change log. It gives a list of k paths, not one path at a time. |
| networkit 11.3 | MIT | No | Made for large analyses; it keeps no Python dict on an edge |
| graph-tool | LGPL-3.0 | Yes | No pip package, only conda or system packages |
| networkx 3.7 | BSD-3-Clause | Yes | About 3.5 times more memory |
