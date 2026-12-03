"""A rustworkx graph whose nodes are NetBox keys such as `dcim.device:9`.

rustworkx names a node by an integer index; the plugin names it by its key, as the change log, the URLs and the
permissions do, so each graph keeps the map between both. Node and edge payloads are attribute dicts.
"""

import gc
import heapq
from collections.abc import Callable, Collection, Iterable, Iterator
from functools import wraps
from itertools import count

import rustworkx as rx

Edge = tuple[str, str, dict]


def without_cycle_collection[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """Pause the cycle collector of Python while the function builds or reads a large graph.

    The graph holds no reference cycle, but each collection of the oldest generation scans all of it again: at 700,000
    nodes, these scans take more than half of the time. Reference counting still frees the memory meanwhile.
    """

    @wraps(function)
    def paused(*args: P.args, **kwargs: P.kwargs) -> R:
        if not gc.isenabled():
            return function(*args, **kwargs)
        gc.disable()
        try:
            return function(*args, **kwargs)
        finally:
            gc.enable()

    return paused


class KeyedGraph:
    def __init__(self, directed: bool = True, multigraph: bool = True):
        self.directed = directed
        self.rx: rx.PyDiGraph | rx.PyGraph = rx.PyDiGraph(multigraph=multigraph) if directed else rx.PyGraph(multigraph=multigraph)
        self._index: dict[str, int] = {}
        # By index: rustworkx gives the index of a removed node to the next node it adds.
        self._keys: list[str | None] = []

    def __contains__(self, key: str) -> bool:
        return key in self._index

    def __len__(self) -> int:
        return len(self._index)

    def __iter__(self) -> Iterator[str]:
        return iter(self._index)

    def _named(self, indices: Iterable[int]) -> list[str]:
        keys = self._keys
        return [keys[index] for index in indices]

    #
    # Nodes and edges
    #

    def add_node(self, key: str, data: dict) -> None:
        """Add the node unless it exists; the payload is `data` itself, so a graph derived from this one shares it."""
        if key not in self._index:
            self._name(key, self.rx.add_node(data))

    def add_nodes(self, nodes: Iterable[tuple[str, dict]]) -> None:
        new = {key: data for key, data in nodes if key not in self._index}
        for key, index in zip(new, self.rx.add_nodes_from(list(new.values())), strict=True):
            self._name(key, index)

    def _name(self, key: str, index: int) -> None:
        self._index[key] = index
        if index == len(self._keys):
            self._keys.append(key)
        else:
            self._keys[index] = key

    def node(self, key: str) -> dict:
        return self.rx[self._index[key]]

    def nodes(self) -> Iterator[tuple[str, dict]]:
        return zip(self._named(self.rx.node_indices()), self.rx.nodes(), strict=True)

    def remove_node(self, key: str) -> None:
        index = self._index.pop(key)
        self.rx.remove_node(index)
        self._keys[index] = None

    def add_edge(self, u: str, v: str, data: dict) -> int:
        """In a graph that is not a multigraph, an edge between the same nodes replaces the payload of the first one."""
        return self.rx.add_edge(self._index[u], self._index[v], data)

    def add_edges(self, edges: Iterable[Edge]) -> None:
        index = self._index
        self.rx.add_edges_from([(index[u], index[v], data) for u, v, data in edges])

    def edges(self) -> Iterator[Edge]:
        keys = self._keys
        return ((keys[u], keys[v], data) for u, v, data in self.rx.weighted_edge_list())

    def indexed_edges(self) -> Iterator[tuple[int, str, str, dict]]:
        """Every edge with its index, which tells two parallel edges apart."""
        keys = self._keys
        return ((edge, keys[u], keys[v], data) for edge, (u, v, data) in self.rx.edge_index_map().items())

    def in_edges(self, key: str) -> list[Edge]:
        keys = self._keys
        return [(keys[u], keys[v], data) for u, v, data in self.rx.in_edges(self._index[key])]

    def indexed_in_edges(self, key: str) -> list[tuple[int, str, dict]]:
        keys = self._keys
        return [
            (edge, keys[self.rx.get_edge_endpoints_by_index(edge)[0]], self.rx.get_edge_data_by_index(edge))
            for edge in self.rx.in_edge_indices(self._index[key])
        ]

    def out_edges(self, key: str) -> list[Edge]:
        keys = self._keys
        return [(keys[u], keys[v], data) for u, v, data in self.rx.out_edges(self._index[key])]

    def incident(self, key: str) -> list[tuple[int, str]]:
        """Each edge of a node of an undirected graph, by index, with the node at its other end."""
        index, keys = self._index[key], self._keys
        return [(edge, keys[v if u == index else u]) for edge, (u, v, _) in self.rx.incident_edge_index_map(index).items()]

    def remove_edges(self, edges: Iterable[int]) -> None:
        for edge in edges:
            self.rx.remove_edge_from_index(edge)

    def remove_edge(self, u: str, v: str) -> None:
        self.rx.remove_edge(self._index[u], self._index[v])

    def has_edge(self, u: str, v: str) -> bool:
        index = self._index
        return u in index and v in index and self.rx.has_edge(index[u], index[v])

    def edge(self, u: str, v: str) -> dict | None:
        """The payload of the edge from u to v, or of the first one in a multigraph."""
        if not self.has_edge(u, v):
            return None
        return self.rx.get_edge_data(self._index[u], self._index[v])

    def number_of_edges(self, u: str, v: str) -> int:
        if u not in self._index or v not in self._index:
            return 0
        return len(self.rx.edge_indices_from_endpoints(self._index[u], self._index[v]))

    def predecessors(self, key: str) -> list[str]:
        # rustworkx lists a neighbour once per parallel edge.
        return self._named(dict.fromkeys(self.rx.predecessor_indices(self._index[key])))

    def successors(self, key: str) -> list[str]:
        return self._named(dict.fromkeys(self.rx.successor_indices(self._index[key])))

    def neighbors(self, key: str, reverse: bool = False, layers: frozenset[str] = frozenset()) -> list[str]:
        """One step away: along the edges, against them with `reverse`, either way when undirected; only `layers` when given."""
        index = self._index[key]
        if not self.directed:
            if not layers:
                return self._named(self.rx.neighbors(index))
            ends = (u if v == index else v for u, v, data in self.rx.incident_edge_index_map(index).values() if data["layer"] in layers)
        elif not layers:
            return self._named(dict.fromkeys(self.rx.predecessor_indices(index) if reverse else self.rx.successor_indices(index)))
        elif reverse:
            ends = (u for u, _, data in self.rx.in_edges(index) if data["layer"] in layers)
        else:
            ends = (v for _, v, data in self.rx.out_edges(index) if data["layer"] in layers)
        return self._named(dict.fromkeys(ends))

    def edges_at(self, keys: Iterable[str]) -> list[Edge]:
        """The edges with an end in `keys`, each once, in the order of `edges`."""
        found: dict[int, tuple[int, int, dict]] = {}
        index = self._index
        if self.directed:
            for key in keys:
                found.update(self.rx.incident_edge_index_map(index[key], all_edges=True))
        else:
            for key in keys:
                found.update(self.rx.incident_edge_index_map(index[key]))
        names = self._keys
        return [(names[u], names[v], data) for _, (u, v, data) in sorted(found.items())]

    def empty_copy(self, directed: bool, keys: Collection[str] | None = None) -> "KeyedGraph":
        """A graph with no edge that is not a multigraph, with the nodes of this one or only `keys`, under the same indices."""
        # The same indices let an edge be copied without its keys, and skip a Python call per node.
        copy = KeyedGraph(directed, multigraph=False)
        kept = self._keys if keys is None else [key if key in keys else None for key in self._keys]
        slots: list[dict | None] = [None] * len(kept)
        for index, data in zip(self.rx.node_indices(), self.rx.nodes(), strict=True):
            slots[index] = data
        copy.rx.add_nodes_from(slots)
        copy.rx.remove_nodes_from([index for index, key in enumerate(kept) if key is None])
        copy._keys = list(kept)
        copy._index = self._index.copy() if keys is None else {key: self._index[key] for key in keys}
        return copy

    def simplified(self) -> "KeyedGraph":
        """The same nodes, with at most one edge between two of them."""
        simple = self.empty_copy(self.directed)
        simple.rx.add_edges_from(self.rx.weighted_edge_list())
        return simple

    @without_cycle_collection
    def undirected(self, layers: Collection[str], weakest: str) -> "KeyedGraph":
        """The same nodes, without direction, with one edge of `layers` between two linked nodes: one of `weakest` only when no other layer links them."""
        undirected = self.empty_copy(directed=False)
        weak, strong = [], []
        for u, v, data in self.rx.weighted_edge_list():
            if (layer := data["layer"]) in layers:
                (weak if layer == weakest else strong).append((u, v, data))
        # The last edge between two nodes wins.
        undirected.rx.add_edges_from(weak)
        undirected.rx.add_edges_from(strong)
        return undirected

    #
    # Algorithms
    #

    def component(self, key: str) -> set[str]:
        return set(self._named(rx.node_connected_component(self.rx, self._index[key])))

    def distances(self, source: str, avoid: Collection[str] = ()) -> dict[str, int]:
        """Hops from the source to every node it reaches without crossing a node of `avoid`, the source excepted."""
        # A breadth-first search in Python: rustworkx 0.18 cannot skip nodes, and a copy of the graph per source grows with the square of the graph.
        blocked = {self._index[key] for key in avoid if key in self._index}
        start = self._index[source]
        hops, frontier, depth = {start: 0}, [start], 0
        neighbors = self.rx.neighbors
        while frontier:
            depth += 1
            reached = []
            for node in frontier:
                for neighbor in neighbors(node):
                    if neighbor not in hops and neighbor not in blocked:
                        hops[neighbor] = depth
                        reached.append(neighbor)
            frontier = reached
        keys = self._keys
        return {keys[index]: count for index, count in hops.items()}

    def articulation_points(self) -> set[str]:
        return set(self._named(rx.articulation_points(self.rx)))

    def bridges(self) -> set[frozenset[str]]:
        keys = self._keys
        return {frozenset((keys[u], keys[v])) for u, v in rx.bridges(self.rx)}


def shortest_simple_paths(graph: KeyedGraph, source: str, target: str) -> Iterator[list[str]]:
    """Simple paths from the shortest, with Yen's algorithm; rustworkx 0.18 has no such generator."""
    found: list[list[str]] = []
    candidates: list[tuple[int, int, list[str]]] = []
    queued: set[tuple[str, ...]] = set()
    order = count()

    def push(path: list[str]) -> None:
        if tuple(path) not in queued:
            queued.add(tuple(path))
            heapq.heappush(candidates, (len(path), next(order), path))

    first = _shortest_path(graph, source, target, set(), set())
    if first is None:
        return
    push(first)
    while candidates:
        _, _, path = heapq.heappop(candidates)
        queued.discard(tuple(path))
        yield path
        found.append(path)
        ignore_nodes: set[str] = set()
        ignore_edges: set[tuple[str, str]] = set()
        for i in range(1, len(path)):
            root = path[:i]
            for previous in found:
                if previous[:i] == root:
                    ignore_edges.add((previous[i - 1], previous[i]))
            spur = _shortest_path(graph, root[-1], target, ignore_nodes, ignore_edges)
            if spur is not None:
                push(root[:-1] + spur)
            ignore_nodes.add(root[-1])


def _shortest_path(graph: KeyedGraph, source: str, target: str, ignore_nodes: set[str], ignore_edges: set[tuple[str, str]]) -> list[str] | None:
    """A bidirectional breadth-first search that skips the given nodes and edges, as networkx does for Yen's algorithm."""
    if source in ignore_nodes or target in ignore_nodes:
        return None
    if source == target:
        return [source]

    def open_edge(u: str, v: str) -> bool:
        return (u, v) not in ignore_edges and (graph.directed or (v, u) not in ignore_edges)

    pred: dict[str, str | None] = {source: None}
    succ: dict[str, str | None] = {target: None}
    forward, backward = [source], [target]
    meet = None
    while forward and backward and meet is None:
        if len(forward) <= len(backward):
            level, forward = forward, []
            for u in level:
                for v in graph.neighbors(u):
                    if v not in ignore_nodes and open_edge(u, v):
                        if v not in pred:
                            pred[v] = u
                            forward.append(v)
                        if v in succ:
                            meet = v
                            break
                if meet is not None:
                    break
        else:
            level, backward = backward, []
            for v in level:
                for u in graph.neighbors(v, reverse=True):
                    if u not in ignore_nodes and open_edge(u, v):
                        if u not in succ:
                            succ[u] = v
                            backward.append(u)
                        if u in pred:
                            meet = u
                            break
                if meet is not None:
                    break
    if meet is None:
        return None
    path = []
    node = meet
    while node is not None:
        path.append(node)
        node = pred[node]
    path.reverse()
    node = succ[meet]
    while node is not None:
        path.append(node)
        node = succ[node]
    return path
