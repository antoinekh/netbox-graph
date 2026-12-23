# Filters and limits

Change impact and Dependencies mode take four optional filters. **By default, an answer keeps the 200 closest results** (the `default_max_results` setting), at any depth, through every layer, and says when the list was cut. A max results of 0 lifts the limit. In Python, `Explorer` has no default limit: the caller passes its own `Limits`.

| Filter | Effect | Impact tab and explorer | API parameter | Command option |
|--------|--------|-------------------------|---------------|----------------|
| Target types | Keep only these types in the results. The search still goes through the other types, so a tunnel two hops away through an interface is found, and its path shows the interface. | Target types | `types=tunnel,ipaddress` | `--types tunnel,ipaddress` |
| Layers | Follow only the edges of these layers: `physical`, `power`, `virtualization`, `services`, `references`. Without `references`, the answer is the curated one. | Layers | `layers=physical,power` | `--layers physical,power` |
| Max depth | Stop the search after this many hops | Max depth | `max_depth=3` | `--max-depth 3` (or `--hops 3`) |
| Max results | Keep only the closest results and say that the list was cut. The search stops one hop after it has enough results, so a shared object stays fast on a large instance. Within the last hop, the results are kept by type, then by ID. Empty: 200. 0: no limit. | Max results | `max_results=50`, `max_results=0` | `--max-results 50`, `--max-results 0` |

Types accept any model: the label (`vpn.tunnel`, `ipam.prefix`), the short name when only one model has it (`tunnel`, `prefix`, `devicetype`), the name of a custom object type (`application`), and the aliases `vm`, `ip`, `feed`, `panel` and `network`. In the UI, the type list holds the types present in the graph (68 on the demo), the curated assets first, then one group per app.

Example: only the tunnels that depend on the hub router, within 3 hops. `Stamford-Yonkers` is there because both of its peers name the hub in their `wan_hub` custom field; follow only the curated layers to leave that link out:

```text
$ manage.py netbox_graph dmi01-scranton-rtr01 --types tunnel --max-depth 3
Change on device dmi01-scranton-rtr01

Impacted by the change (2)
  Tunnels (2)
    2  DMVPN-DM   via dmi01-scranton-rtr01 Tunnel0
    3  Stamford-Yonkers   via dmi01-yonkers-rtr01 > dmi01-yonkers-rtr01 Tunnel1

Depends on (0)

Contacts to notify (3)
  Dwight Schrute: Operational contact of device dmi01-scranton-rtr01; Operational contact of site DM-Scranton
  Michael Scott: Administrative contact of site DM-Scranton; Administrative contact of tunnel DMVPN-DM
  Pamela Halpert: Administrative contact of site DM-Scranton
```

With `--layers physical,power,virtualization,services`, only `DMVPN-DM` is left.

The same filters on the Impact tab: `/dcim/devices/9/impact/?target_types=vpn.tunnel&max_depth=3&layers=services&layers=physical`.

The filters apply to both lists, "impacted by the change" and "depends on". The contacts follow the shown results.

Path mode is different: it lists paths, and the number of paths between two objects can grow very fast with the depth. It keeps a default of 10 hops and 10 paths, which you can raise up to 30 hops and 100 paths on the page and in the API. The command line takes any number of hops and lists 10 paths at most.
