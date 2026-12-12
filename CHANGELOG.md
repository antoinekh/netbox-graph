# Changelog

All notable changes to this project are documented here.

## Unreleased

- Replace networkx with rustworkx: at 100 copies of the demo data, each process keeps 0.8 GiB instead of 3.1 GiB for the graph and its views.
- Make the graph build grow linearly with the network: at 100 copies of the demo data, the dependency graph builds in 3.4 s instead of 22 s, an explorer view in 0.7 s instead of 7 s, and the single points of failure run in 1.5 s instead of 3.7 s.
- Add `docs/rustworkx.md`: the networkx and rustworkx measurements on the demo data and at 20 and 100 copies, and the checks that both give the same answers.
- Add a demo video to the README: change impact, dependencies, paths, failure simulation and single points of failure on the demo data.
- Show a capture of the dependency explorer at the top of the README, with how to read it.
- Write the paths of the development guide relative to the plugin directory, and name the dev secret key and token pepper after the project.
- Fix a change that commits late in the change log: the graph cache reads again the keys it has not seen yet, so the change is no longer skipped until the next full build.
- Fix the reason of a failure and of a contact to notify: an object that the user may not view is named as a hidden object.
- Make change impact and Dependencies mode stop the search as soon as they hold more results than the max results, and load the names of the kept results only.
- Make the failure simulation and the single points of failure read the graph once, then visit only the objects next to what is down; draw the failure only for the What if page and the API.
- Read the contacts to notify, the type list and the single points of failure page permissions without a scan of the whole graph.
- Fix the "Run now" button of the single points of failure page: two requests at the same moment queue a single run. The page also shows a run that failed after the result.
- Make the graph state explicit: the explorer is the only writer of its graph and drops a graph changed halfway, one rule chooses how the cache follows the change log, and each node has a name state, so a changed object keeps its last name until it is loaded again.
- Make the failure simulation rule explicit: the state of an object only gets worse within one simulation.
- Keep the selection of the graph view in one state: a second click on a selected object clears it, as for a result.
- Name the drawing roles, the explorer modes and the path choices with an `Enum`.
- Move the settings to `settings.py` and the root search to `graph.py`, remove the unused edge class of the graph edges, and name the link kinds of Path mode with an `Enum`.
- Shorten the documentation: `DEMO.md` keeps four scenarios, the README table keeps six questions, and the stale performance and next step text is corrected.
- Fix an HTTP 500 error in the explorer and the API for a port mapping: a model without NetBox object permissions now uses the view permission of its model.

## 0.1.0 - 2026-11-18

First proof of concept.

- Build a typed graph from the NetBox data: physical, power, virtualization, services and context layers, plus a references layer for every other stored link.
- Answer change impact, dependencies, paths between two objects, failure simulation and single points of failure.
- Add the Impact and Dependencies tabs, the Dependency explorer, the What if page, the single points of failure page, the REST API and the management commands.
- Keep one graph per process, built once and updated from the NetBox change log.
- Filter every answer with the NetBox object permissions.
- Add the demo seed, the test suite and the documentation.
- Publish under the MIT license.
