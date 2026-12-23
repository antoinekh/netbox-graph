# REST API and Python

## REST API

All endpoints are read-only and return JSON. Objects are named by their key, `app_label.model:pk`, for example `dcim.device:9`.

A number outside its bounds, or a key that is not one, gets a 400 answer that says why: `max_depth` starts at 1, `max_results` at 0 (no limit), `max_hops` goes from 1 to 30 and `max_paths` from 1 to 100. `limit` starts at 1, and a value above 200 gives 200 objects.

| Endpoint | Answer |
|----------|--------|
| `GET /api/plugins/graph/impact/?object=<key>&types=&layers=&max_depth=&max_results=` | Change impact of any object of the graph, custom objects included: impacted assets with paths, what it depends on, contacts, graph, `truncated` flags |
| `GET /api/plugins/graph/dependencies/?source=<key>&types=&layers=&direction=downstream\|upstream\|any&max_depth=&max_results=` | Dependencies mode |
| `GET /api/plugins/graph/path/?a=<key>&b=<key>&max_hops=10&max_paths=10&shortest=true\|false` | Path mode |
| `GET /api/plugins/graph/failure/?objects=<key>&objects=<key>` | Failure simulation of the objects, as on the What if page: failed objects, impacted objects per layer, graph |
| `GET /api/plugins/graph/objects/?q=&failable=true&limit=50` | The objects that match a name, from the NetBox search index, in the format of a NetBox list: every object of the graph, custom objects included, or with `failable=true` only the objects that can fail. The search fields of the explorer and the What if page read it |

```bash
curl -s -H "Authorization: Bearer nbt_<key>.<token>" \
  "http://localhost:8000/api/plugins/graph/impact/?object=dcim.device:9&types=tunnel&max_depth=3"
```

## Use it from Python

In `manage.py nbshell`, a script or a custom check:

```python
from dcim.models import Device
from netbox_graph.impact import Direction, Explorer, Limits, resolve_types
from netbox_graph.simulation import simulate_failure

explorer = Explorer()                       # builds the graph once
router = Device.objects.get(name="dmi01-scranton-rtr01")

impact = explorer.change_impact(router, Limits(max_depth=3, target_models=resolve_types(["tunnel"])))
for item in impact.dependents:
    print(item.hops, item.asset.name, [step.asset.name for step in item.path])

vms = explorer.dependencies_of(router, Direction.DOWNSTREAM, Limits(target_models=resolve_types(["vm"])))
paths = explorer.paths_between(router, Device.objects.get(name="dmi01-akron-rtr01"), shortest_only=False)
report = simulate_failure([router], explorer.topology)   # reuse the same graph
```

Reuse one `Explorer` for several questions: the graph is built only once.
