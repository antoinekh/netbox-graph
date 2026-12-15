# Changelog

All notable changes to this project are documented here.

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
