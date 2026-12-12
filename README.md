# NetBox Graph

A proof-of-concept NetBox plugin that answers one question from the data already in NetBox: **if I change this asset, which other assets are impacted?** It also answers the questions around it: what does this asset depend on, how are two assets linked, what really breaks if it fails, and where are the single points of failure.

![Dependency explorer: the virtual machines and applications that a change on Scranton Feed A reaches, with the path to the ERP application highlighted](docs/explorer-graph.png)

A change on the power feed `Scranton Feed A` (red, on the left) reaches 4 virtual machines and 2 applications (purple). Each column is one hop. The selected result, the ERP application, shows its path in the list on the right: power feed, PDU, ESXi host, virtual machine, application. Solid links come from the cabling, power, cluster and service rules; the dashed link is a reference found in the data, here the server list of a custom object.

No plugin table: the plugin reads NetBox and builds a graph in memory with [rustworkx](https://www.rustworkx.org/), once per process, then keeps it up to date from the NetBox change log. The graph holds every relation between two NetBox objects: foreign keys, many-to-many fields, generic (polymorphic) keys, object custom fields, the models of other plugins and [custom objects](https://github.com/netboxlabs/netbox-custom-objects). Curated rules on top of it give a direction to cables, power, virtualization and tunnels.

https://github.com/user-attachments/assets/55548953-602a-4655-b7d0-fe41ebb9d1ad

> [!IMPORTANT]
> This is a proof of concept for NetBox 4.7, tested on the NetBox demo data plus a small seed of demo objects, with `netbox-custom-objects` 1.0.0. Read [the limits of this PoC](docs/limits.md) before you trust an answer. [DEMO.md](DEMO.md) shows four scenarios with their real output.

## What it answers

| Question | Where | Example from the demo |
|----------|-------|-----------------------|
| If I change A, which assets are impacted? | Impact tab, Dependency explorer, `netbox_graph A` | A change on `dmi01-scranton-rtr01` reaches 114 assets: the 12 branch routers that name it as their WAN hub in a custom field, the Scranton switch, ESXi hosts, cluster and 4 VMs, 2 tunnels, a voice L2VPN, 2 applications (custom objects) and 32 IP addresses |
| What does A depend on? | Impact tab, Dependency explorer | `dm-erp01` depends on its cluster, both ESXi hosts, the switch, the router, two circuits, the MPLS cloud, the PDU, a feed and a panel |
| How are A and B linked? | Dependency explorer, Path mode | `ncsu117-distswitch1` and `ncsu128-distswitch1`: 2 paths of 8 hops, one through each core switch |
| If A fails, what loses service? | What if page, `netbox_graph --failure A` | `ncsu-coreswitch1` fails: nothing, the buildings keep the second core switch |
| Where are the single points of failure? | Single points of failure page | `Scranton Feed A`: 5 devices, 4 VMs, 2 services |
| What is A directly linked to? | Dependencies tab, on every model | Forward and reverse fields, generic relations, object custom fields and custom object fields |

The answers can be filtered by target type, layer, max depth and max results: see [docs/filters.md](docs/filters.md).

## Architecture

![Architecture: NetBox data, graph builder, two analyses, UI, API and CLI](docs/architecture.drawio.svg)

The modules are listed in [docs/development.md](docs/development.md#code-layout). The diagrams in `docs/` are draw.io SVG files: open them in draw.io to edit them.

## Installation

The plugin needs NetBox 4.7 and `rustworkx` 0.18 or later.

```bash
source /opt/netbox/venv/bin/activate
pip install -e /path/to/netbox-graph
```

Add the plugin to `PLUGINS` in `configuration.py` and restart NetBox. There is no migration: the plugin has no model.

Run the NetBox background worker (`manage.py rqworker`): it computes the single points of failure. The settings are in [docs/configuration.md](docs/configuration.md).

The local development environment (NetBox from source, PostgreSQL and Redis in Docker, demo data) is described in [dev/README.md](dev/README.md).

## Documentation

| Topic | Page |
|-------|------|
| How the graph is built from NetBox, kept up to date from the change log, and queried with rustworkx; the references layer | [docs/graph.md](docs/graph.md) |
| The rules on top of the graph: tunnels, references, parts, failure simulation, direct relations; change impact versus failure | [docs/rules.md](docs/rules.md) |
| Target types, layers, max depth and max results | [docs/filters.md](docs/filters.md) |
| Measured performance, the larger scale, and why there is no graph database | [docs/performance.md](docs/performance.md) |
| networkx versus rustworkx: the measured results, the same answers, Yen's algorithm | [docs/rustworkx.md](docs/rustworkx.md) |
| The pages, the graph view and the permissions | [docs/ui.md](docs/ui.md) |
| The REST API and the Python API | [docs/api.md](docs/api.md) |
| The `netbox_graph` command | [docs/cli.md](docs/cli.md) |
| The plugin settings | [docs/configuration.md](docs/configuration.md) |
| The demo data, the tests and the code layout | [docs/development.md](docs/development.md) |
| The comparison with Infrahub Graph Traversal | [docs/infrahub.md](docs/infrahub.md) |
| The limits of this PoC | [docs/limits.md](docs/limits.md) |
| Four demo scenarios with their real output | [DEMO.md](DEMO.md) |
| The local development environment | [dev/README.md](dev/README.md) |
