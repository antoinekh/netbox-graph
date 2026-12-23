# Rules, failures and direct relations

## Rules on top of the graph

- **Tunnels.** A change on a hub reaches every spoke. A change on a peer reaches the other peer. A change on a spoke reaches only the tunnel.
- **References.** The holder depends on what it references. Where a curated layer already links two objects, its edge wins and the reference is left out: the cable orientation and the tunnel rules stay as they are.
- **Parts.** An interface, a port, a bay, a module or a port mapping is part of its device; a VM interface or disk is part of its VM; a component template is part of its device type. The parts of the source appear in the paths, not in the results. The parts of a result are listed only when the result itself is not, so a change on a router lists the impacted devices, not their 900 interfaces. A type filter that asks for a part type (`interface`) lists every part.
- **VLANs.** A VLAN depends on the interfaces that carry it, and an L2VPN on its VLAN and interface terminations.
- **IP addresses** depend on their interface, so on its device or VM. The virtual IP of an FHRP group depends on the group, through the references.
- **Contacts** are never traversed. They can be assigned to any object, a rack or a tenant included. The answer lists the contacts of the source, of every shown result and of the sites of the shown devices.

### Failure simulation, step by step

What can fail: a device, a site, a location or a rack, a cable, an interface, a front or rear port, a power panel or feed, a circuit, a provider network, a cluster, a VM, a VLAN, a tunnel and an L2VPN. A site, a location (with its child locations) or a rack fails every device in it, as in a power cut of a building or a room. A port fails as its cable, which the physical layer can cut; a port without a cable cannot fail. Other objects (a tag, a tenant, a device type, an application) do not fail: a change on them is a change impact question.

1. **Power.** A powered object goes dark when every one of its power inputs is gone: failed supplier or failed cable. A device with an A feed and a B feed survives one panel.
2. **Reachability.** The objects that reached a root before the failure and no longer reach one are isolated. Redundant uplinks keep a device up.
3. **Circuits.** A circuit whose device at one end is down is degraded.
4. **Virtualization.** A cluster is down when every host is down, degraded when some are. A VM is down when its pinned host or its cluster is down.
5. **Services.** An interface is down with its device; a VLAN when every interface that carries it is down; a tunnel when every hub, a peer, or every spoke is down (degraded when some spokes are); an L2VPN when fewer than two terminations remain.
6. **Contacts** of every failed or impacted object are listed with the reason to notify them.

Within one simulation, the state of an object only gets worse: a degraded object can still go down, a down object stays down, and a failed object stays failed.

### Direct relations: the four storage patterns

`discover_relations(obj)` works on any NetBox object, plugin object or custom object, by ORM introspection, without the graph:

1. **Forward fields**: foreign keys, one-to-one and many-to-many fields, tags included, and generic foreign keys.
2. **Reverse fields**: every reverse relation, hidden ones included (`related_name="+"`): the devices whose primary IP is this address, the custom objects whose multi-object field lists this object. Each is labeled `<holder type> (<field>)`, for example `interface (device)` or `Application (site)`.
3. **Generic relations stored as a content type and an id**: every `GenericForeignKey` of every installed model, found from the model metadata (19 in NetBox 4.7 outside the bookkeeping models: contact assignments, IP address assignments, prefix and VLAN group scopes, cable terminations, services...), and the polymorphic fields of custom objects. For a device or a VM, the plugin also queries them on its components, so the IPs and cables of its interfaces show up with `via <interface>`. A link record shows its other end: the cable, not the cable termination row.
4. **Object and multi-object custom fields**: objects whose custom field points to this object, and objects this object points to.

Each relation is classed **impact** or **context** by `EDGE_CLASSES` in `relations.py`, keyed by the model on the other side of the relation. Change this mapping to tune the classification.

## Change impact and failure are two different questions

![Change impact versus failure simulation on ncsu-coreswitch1](change-vs-failure.drawio.svg)

Change impact lists **exposure**: every asset that depends on the changed one, whatever the redundancy. It answers the CAB question "who must know, what must we watch". Failure simulation lists **outage**: only what loses every path to a root, after power, redundancy and service rules. The same core switch has 18 impacted assets on a change and none on a failure.
