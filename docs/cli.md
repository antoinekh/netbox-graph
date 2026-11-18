# Command line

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
