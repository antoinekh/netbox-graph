# Configuration

```python
PLUGINS = ["netbox_graph_explorer"]

PLUGINS_CONFIG = {
    "netbox_graph_explorer": {
        "root_roles": ["core-switch"],
        "root_provider_networks": True,
        "root_circuit_types": ["internet"],
        "role_tiers": ["core-switch", "router", "distribution-switch", "tor-switch", "access-switch"],
        "reference_excluded_models": ["extras.journalentry", "extras.imageattachment"],
        "default_max_results": 200,
        "graph_max_age": 3600,
        "graph_max_changes": 500,
        "spof_interval": 60,
    },
}
```

| Setting | Default | Meaning |
|---------|---------|---------|
| `root_roles` | `["core-switch"]` | Device role slugs that traffic must reach |
| `root_provider_networks` | `True` | Provider networks are roots |
| `root_circuit_types` | `["internet"]` | Circuit type slugs that lead to an unmodeled network, so they are roots |
| `role_tiers` | see above | Fallback for a site that reaches no root: its devices of the first role found in this list become roots |
| `reference_excluded_models` | journal entries, image attachments | Model labels left out of the references layer. Add shared models that link too much for your use, for example `"extras.tag"` or `"tenancy.tenant"` |
| `default_max_results` | `200` | Results kept when a page, the API or the command gives no max results; 0 or `None` means no limit |
| `graph_max_age` | `3600` | Seconds after which a process builds its graph again, to catch the changes that the change log misses |
| `graph_max_changes` | `500` | More change log entries than this at once build the graph again, instead of applying them one by one |
| `spof_interval` | `60` | Minutes between two runs of the single points of failure job |
