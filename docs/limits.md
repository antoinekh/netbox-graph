# Limits of this PoC

This plugin is a proof of concept. It shows that NetBox already holds enough data to answer "what does a change on this asset impact", and how the answer could look. It is not ready for production. Know these limits before you use an answer.

**The answer is only as good as the model.**

- A dependency that NetBox does not hold does not exist for the plugin: BGP sessions, IGP adjacencies, MPLS LSPs, the underlay path of an overlay, application dependencies between VMs. The DMVPN tunnel rides on the Internet circuits, but nothing in NetBox says so.
- The physical layer comes from traced cable paths. An incomplete path, an uncabled device or a missing patch panel changes the answer. A device with no cabled power port is assumed always powered.
- LAGs, virtual chassis and FHRP groups are references, not redundancy: the failure simulation ignores them. Wireless links, virtual circuits and front-to-rear port mappings inside a device are not followed beyond what the cable path already holds.
- The physical layer is drawn between devices, not between interfaces. Interfaces come from the references layer: an interface depends on its device and its cable, and an IP on its interface.

**"The holder depends on what it references" is a rule of thumb.**

- It is right for most fields: a device and its site, type, role, tenant and tags; a prefix and its scope; an application and its servers. It is wrong for some: a virtual chassis depends on its master device, and the master depends on its virtual chassis; a config context depends on the sites it applies to, when the devices of those sites depend on the config context. The curated layers fix the direction only for cables, power, clusters and tunnels.
- Shared objects make long answers. A change on a tag, a tenant, a role or a device type reaches every object that uses it, and everything behind those objects. That is correct for change impact, but it can be thousands of rows. Use the type, layer and depth filters, or add the model to `reference_excluded_models`.
- An answer through references can be surprising. The 12 branch routers name the hub router in their `wan_hub` custom field, so a change on the hub reaches the branches, their switches and their circuits. The data says so; the plugin cannot know whether `wan_hub` is a real dependency or a note.
- Contacts stay in the context layer: they are notified, never traversed.

**The orientation is a design choice.**

- Roots come from the configuration. A wrong root gives wrong directions on the cables, so wrong impacts and wrong failures.
- A cable between two objects at the same distance from every root (a link between two peers) gets no direction, so neither end depends on the other.
- A change can loop back: a branch router depends on its MPLS circuit, and the circuit also depends on the router through the Internet root. Both directions are true from the network point of view, but they make "depends on" lists longer than a human would write.

**Exposure is not outage.**

- Change impact lists every dependent asset. Whether it breaks depends on redundancy (the failure simulation covers cabling, power, clusters and tunnels) and on things the plugin cannot see: protocol timers, application failover, maintenance windows.
- The failure simulation has simple rules: a cluster survives while one host is up, whatever its capacity; an L2VPN is down below two terminations; a degraded circuit is only a notice.

**Scale and freshness.**

- The graph is built once per process and updated from the change log. Each web worker keeps its own copy, and a change on a curated object rebuilds the curated layers: see [At a larger scale](performance.md#at-a-larger-scale). Changes that NetBox does not log wait for the next full build (`graph_max_age`).
- The change log is read in primary key order. Two edits saved at the same moment can commit out of that order, so a process can read the later one first and skip the earlier one. The skipped change also waits for the next full build.
- The graph view draws every object of the answer. Beyond a few hundred cards it becomes slow and hard to read; use the filters.
- The single points of failure run in a background job, one simulation per candidate. The page shows a result up to `spof_interval` minutes old, and needs a running `rqworker`.
- The graph has no time and no branch: it cannot tell the impact of a planned change in a `netbox-branching` branch, as Infrahub does.

**Engineering shortcuts.**

- Only NetBox 4.7 is tested, with the demo data. `get_default_template()` and the `_path` and `_site` cached fields are NetBox internals, not the public plugin API.
- Only `netbox-custom-objects` 1.0.0 is tested. The polymorphic multi-object fields of custom objects are read from the plugin link tables (`source`, `content_type_id`, `object_id` columns, table named `custom_objects_<id>_<field>`), an internal of that plugin. Custom object pages get no plugin tab.
- The type of a custom object is named after its type (`application`), but its graph key uses the generated model name (`netbox_custom_objects.table3model:1`).
- The search fields find what the NetBox search index holds. An object of a model without a search index (a model of another plugin that does not register one) can be a source only through its key in the URL.
- The tabs are registered once, when NetBox starts. A model added later (a new plugin) needs a restart.
- The permission filter removes the objects a user may not view and hides them in the paths, but the reason text of a simulated failure ("pinned to host X", "no power (fed by X)") and of a contact to notify names the objects it comes from, even when the user may not view them.

## Next steps

- Impact of a planned change in a `netbox-branching` branch, before the merge, as Infrahub does.
- An event rule or a check that blocks a change request on a single point of failure.
- FHRP groups, LAGs and virtual chassis as redundancy in the failure simulation.
- Routing relationships (BGP sessions, IGP adjacencies) as custom objects.
- One shared graph process instead of one graph per web worker, and the cable orientation and power paths updated in place.
