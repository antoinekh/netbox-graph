# Command line

```bash
manage.py netbox_graph dmi01-scranton-rtr01                          # change impact of a device
manage.py netbox_graph dmi01-scranton-rtr01 --types tunnel --max-depth 3
manage.py netbox_graph feed:"Scranton Feed A" --types vm --max-results 10
manage.py netbox_graph site:DM-Scranton --types prefix,application   # any type, custom objects included
manage.py netbox_graph application:ERP --layers references           # what a custom object depends on
manage.py netbox_graph dcim.site:10                                  # any object by its key
manage.py netbox_graph --failure circuit:KKDG4923 circuit:1002840283  # failure of several objects
manage.py netbox_graph --path ncsu117-distswitch1 ncsu128-distswitch1  # paths between two objects
manage.py netbox_graph --path --all-paths --hops 10 A B              # the 10 shortest paths within 10 hops
manage.py netbox_graph --relations dmi01-scranton-rtr01              # direct relations
manage.py netbox_graph --spof --site DM-Scranton                     # single points of failure
manage.py netbox_graph_inventory                                     # what the data contains, per layer
manage.py seed_netbox_graph_demo                                     # add the demo objects (idempotent)
```

A bare name is a device. Any other object is `<type>:<name>`, with the same type names as `--types` (`panel:`, `feed:`, `circuit:`, `network:`, `cable:`, `vm:`, `devicetype:`...). The object is found by its `name`, its `slug` (`devicetype:isr1111`) or its circuit ID (`circuit:KKDG4923`), then by its ID when the value is a number (`cable:124`, `vlan:7`). `<app_label.model>:<id>` names any object by its graph key.
