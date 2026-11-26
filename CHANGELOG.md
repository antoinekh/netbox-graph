# Changelog

All notable changes to this project are documented here.

## Unreleased

- Fix a change that commits late in the change log: the graph cache reads again the keys it has not seen yet, so the change is no longer skipped until the next full build.
- Fix the reason of a failure and of a contact to notify: an object that the user may not view is named as a hidden object.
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
