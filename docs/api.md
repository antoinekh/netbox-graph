# REST API and Python

## REST API

All endpoints are read-only and return JSON. Objects are named by their key, `app_label.model:pk`, for example `dcim.device:9`.

| Endpoint | Answer |
|----------|--------|
| `GET /api/plugins/graph-explorer/devices/<id>/impact/?types=&layers=&max_depth=&max_results=` | Change impact of a device: impacted assets with paths, what it depends on, contacts, graph, `truncated` flags |
| `GET /api/plugins/graph-explorer/impact/?object=<key>&types=&layers=&max_depth=&max_results=` | Change impact of any object of the graph, custom objects included |
| `GET /api/plugins/graph-explorer/dependencies/?source=<key>&types=&layers=&direction=downstream\|upstream\|any&max_depth=&max_results=` | Dependencies mode |
| `GET /api/plugins/graph-explorer/path/?a=<key>&b=<key>&max_hops=10&max_paths=10&shortest=true\|false` | Path mode |
| `GET /api/plugins/graph-explorer/devices/<id>/failure/` | Failure simulation of a device |
| `GET /api/plugins/graph-explorer/objects/?q=&failable=true` | The objects that match a name, from the NetBox search index, in the format of a NetBox list: every object of the graph, custom objects included, or with `failable=true` only the objects that can fail. The search fields of the explorer and the What if page read it |

```bash
curl -s -H "Authorization: Bearer nbt_<key>.<token>" \
  "http://localhost:8000/api/plugins/graph-explorer/impact/?object=dcim.device:9&types=tunnel&max_depth=3"
```

## Use it from Python

In `manage.py nbshell`, a script or a custom check:

```python
from dcim.models import Device
from netbox_graph_explorer.impact import Direction, Explorer, Limits, resolve_types
from netbox_graph_explorer.simulation import simulate_failure

explorer = Explorer()                       # builds the graph once
router = Device.objects.get(name="dmi01-scranton-rtr01")

impact = explorer.change_impact(router, Limits(max_depth=3, target_models=resolve_types(["tunnel"])))
for item in impact.dependents:
    print(item.hops, item.asset.name, [step.asset.name for step in item.path])

vms = explorer.dependencies_of(router, Direction.DOWNSTREAM, Limits(target_models=resolve_types(["vm"])))
paths = explorer.paths_between(router, Device.objects.get(name="dmi01-akron-rtr01"), shortest_only=False)
report = simulate_failure([router], explorer.graph)   # reuse the same graph
```

Reuse one `Explorer` for several questions: the graph is built only once.
