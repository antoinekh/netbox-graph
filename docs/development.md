# Demo data, tests and code layout

## Demo data

The NetBox demo data has cables, circuits and power outlets, but no tunnel, no L2VPN, no cabled power feed, no cluster host and no object custom field. `seed_netbox_graph_demo` adds a small, realistic set on top of it, tagged `netbox-graph-demo`, and can run again without creating anything twice:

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
python manage.py test netbox_graph --keepdb
```

100 tests cover relation discovery, the references layer, change impact and its filters, paths, tunnels, power redundancy, the failure simulation, the graph cache, the single points of failure job, the pages, the API and the permissions.

3 of these tests need `netbox-custom-objects`: they build a custom object type with the four kinds of object fields and check the change impact and the direct relations through each kind. Without the plugin, they are skipped.

## Code layout

```text
netbox_graph/
  keyed.py          KeyedGraph: a rustworkx graph addressed by NetBox key, its views, Yen's k shortest paths
  graph.py          build_graph(): the five curated layers, node and edge attributes, roots, describe(), contacts to notify
  references.py     add_references_layer(): every other stored link, of every model
  relations.py      discover_relations(), EDGE_CLASSES (impact or context), LINK_MODELS, ignored models
  impact.py         dependency graph, Limits, change impact, Dependencies mode, Path mode
  cache.py          the graph of the process, updated from the change log
  simulation.py     Topology, failure simulation, single points of failure
  jobs.py           the single points of failure background job
  permissions.py    filters every answer by the objects the user may view
  settings.py       the plugin settings
  forms.py          filters of the Impact tab and the explorer, What if form
  views.py          tabs, explorer, What if and SPOF pages
  api/              REST endpoints
  management/       netbox_graph, netbox_graph_inventory, seed_netbox_graph_demo
  templates/, static/   pages, graph script, Cytoscape.js
  tests/
docs/               draw.io SVG diagrams
dev/                local environment: docker-compose.yml, configuration.py, README.md
```
