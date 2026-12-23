# Changelog

All notable changes to this project are documented here.

## Unreleased

Fixed:

- The graph builds when an IP address belongs to an FHRP group, or when a tunnel termination has no interface. Before, one such object made every page of the plugin fail.
- The graph builds when a custom field names a deleted device: NetBox keeps the value after the delete. Before, this also made every page fail.
- The build reads one consistent state of the database. Before, an object created during the build could make it fail.
- What if accepts an object that only the references layer holds: a VLAN without an L2VPN, a cluster without a host, a tunnel without a termination.
- A device bay, or an interface with a device in a custom field, is named after its own device, not after the other one.
- Contacts are found on every object, a rack, a tenant or a prefix included, and a renamed contact role shows its new name.
- A failure drawing links a contact only to its own objects, not to a neighbour of an object that is not drawn.
- A single network cable is a single point of failure even when a power cable also links the two devices.
- The same question gives the same paths, drawing and ranking each time, in every process.
- An answer no longer gives the name of a tunnel, or the port names of a device, that the user may not view.
- The API answers 400 instead of 500 to a negative `max_paths` or a key without a number, and checks the bounds of every number. Path mode stops at 30 hops and 100 paths on the page and in the API.
- The search of the What if page is not cut short by the matches that cannot fail.
- An object without a page has no empty link in the result tables.

Changed:

- Build the curated layers with 39 queries instead of 97 on the demo data, and twice as fast. No layer runs one query per object anymore.
- Read the direct relations of an object with a number of queries that does not depend on how many it has: the Dependencies tab of a device with 500 interfaces runs 101 queries instead of 616.
- Build the undirected views of the graph only when a path needs them.
- Keep only the last two results of the single points of failure job.

## 0.1.0 - 2026-11-18

First proof of concept.

- Build a typed graph from the NetBox data with rustworkx: physical, power, virtualization, services and context layers, plus a references layer for every other stored link, plugins and custom objects included.
- Keep one graph per process, built on first use and updated from the NetBox change log.
- Grow linearly with the network: at 100 copies of the demo data, the graph builds in 3.4 s, an explorer view answers in 0.7 s, the single points of failure run in 1.5 s, and each process keeps 0.8 GiB for the graph and its views.
- Answer change impact, dependencies, paths between two objects, failure simulation and single points of failure.
- Filter every answer with the NetBox object permissions: an object the user may not view is named as a hidden object.
- Add the Impact and Dependencies tabs on every model, the Dependency explorer, the What if page and the single points of failure page, computed by a background job with a "Run now" button.
- Draw each answer as a graph of cards in the NetBox theme, dark mode included, with the results and their sites beside it: select a result to highlight its path.
- Start a large graph at a readable zoom on the source, with the cards of one column aligned.
- Show relation names as words (`device type`) and the single points of failure kinds as "Power", "Single path" and "Single cable".
- Add the REST API and the management commands.
- Add the demo seed, the test suite, the documentation, a demo video and a capture in the README, and the networkx and rustworkx measurements in `docs/rustworkx.md`.
- Publish under the MIT license.
