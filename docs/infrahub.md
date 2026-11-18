# Close to Infrahub Graph Traversal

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
| Graph database (Neo4j), traversal in Cypher | Relational database, graph built in Python once per process and updated from the change log; see [Does it use a graph database?](performance.md#does-it-use-a-graph-database) |
| Layered graph, result list beside it, path highlighted with relationship names | The same: see [The graph view](ui.md#the-graph-view) |
