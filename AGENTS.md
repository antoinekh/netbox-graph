# NetBox Graph

NetBox Graph is a proof-of-concept NetBox plugin. It answers one question from the data already in NetBox: if I change this asset, which other assets are impacted? It also answers what an object depends on, how two objects are linked, what loses service when an object fails, and where the single points of failure are.

The plugin has no database model and no migration. It reads NetBox, builds a graph in memory with networkx, and keeps it up to date from the NetBox change log.

## Stack and compatibility

- NetBox 4.7.x and Python 3.12 or later.
- networkx for the graph. setuptools for the package. ruff for lint, line length 140.
- `netbox-custom-objects` 1.0.0 is optional. Three tests are skipped without it.
- Only NetBox 4.7 and `netbox-custom-objects` 1.0.0 are tested. The plugin uses some NetBox internals, listed under Traps.

## Layout

```text
netbox_graph/
  __init__.py       PluginConfig, default settings, version
  graph.py          build_graph(): curated layers, node and edge attributes, roots, describe(), contacts
  references.py     every other stored link between two objects, of any model
  relations.py      direct relations of one object, EDGE_CLASSES, LINK_MODELS, ignored models
  impact.py         dependency graph, roots orientation, Limits, change impact, dependencies, paths
  cache.py          one graph per process, updated from ObjectChange
  simulation.py     Topology, failure simulation, single points of failure
  jobs.py           the single points of failure background job
  permissions.py    filters every answer with the NetBox object permissions
  settings.py       the plugin settings
  forms.py          Impact and explorer filters, What if form, object search
  views.py          Impact and Dependencies tabs, explorer, What if, SPOF page
  api/              REST endpoints
  management/       netbox_graph, netbox_graph_inventory, seed_netbox_graph_demo
  templates/, static/   pages, graph script, vendored Cytoscape.js
  tests/            the test suite
docs/               topic pages and draw.io SVG diagrams
dev/                local NetBox environment: docker-compose.yml, configuration.py, README.md
```

## Local development

The full procedure is in `dev/README.md`. The short version:

- NetBox source: `/home/antoine/tools/perso/netbox/netbox`, tag `v4.7.5`.
- NetBox virtualenv: `/home/antoine/tools/perso/netbox/netbox/venv`.
- PostgreSQL on `localhost:5434`, Redis on `localhost:6381`, web UI on `http://localhost:8000` (`admin` / `admin`).
- The plugin source is `/home/antoine/tools/perso/netbox/netbox-graph`.

Install the plugin in editable mode:

```bash
VIRTUAL_ENV=/home/antoine/tools/perso/netbox/netbox/venv uv pip install -e /home/antoine/tools/perso/netbox/netbox-graph
```

The dev NetBox configuration is a symlink to `dev/configuration.py`. Re-point it after a directory move:

```bash
ln -sfn /home/antoine/tools/perso/netbox/netbox-graph/dev/configuration.py /home/antoine/tools/perso/netbox/netbox/netbox/netbox/configuration.py
```

Start the services and the web server:

```bash
cd /home/antoine/tools/perso/netbox/netbox-graph/dev
docker compose up -d --wait
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py runserver 0.0.0.0:8000
```

Start the background worker in a second terminal. It runs the single points of failure job:

```bash
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py rqworker
```

After a NetBox upgrade, collect the static files. NetBox reads some of them from disk, for example the rack elevation CSS:

```bash
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py collectstatic --no-input
```

## Tests and checks

Run the tests from the NetBox source directory:

```bash
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py test netbox_graph --keepdb
```

Run one test suite at a time. Two runs share the same test database.

Run the lint check from the plugin root:

```bash
uvx ruff check .
```

Do not run `ruff format` on the whole repository. The existing code is not formatter-clean, and a full reformat buries the real change.

The demo data is described in `docs/development.md`. Reload it with the procedure in `dev/README.md`. The seed command is `manage.py seed_netbox_graph_demo`.

Useful commands, from the NetBox source directory:

```bash
../venv/bin/python manage.py netbox_graph_inventory
../venv/bin/python manage.py netbox_graph dmi01-scranton-rtr01
../venv/bin/python manage.py netbox_graph --failure ncsu-coreswitch1
../venv/bin/python manage.py netbox_graph --spof --site DM-Scranton
```

## Architecture

The graph has six layers. Five are curated by `graph.py`: physical, power, virtualization, services and context. The sixth is built by `references.py` from every other stored link, of every installed model, plugins and custom objects included.

`build_graph()` adds the curated layers. `add_references_layer()` adds the references. `dependency_graph()` in `impact.py` gives a direction to the edges: an edge goes from what is needed to what needs it. Cabling gets its direction from the roots, which come from the plugin settings. Power, virtualization and services already have a direction. A reference says that the holder depends on the target, unless a curated layer already links both objects.

`Explorer` builds the dependency graph and answers three questions: change impact, dependencies in one direction, and paths between two objects. It also builds the drawings for the UI.

`Simulation` runs a failure scenario layer by layer: power, reachability of the roots, clusters and VMs, tunnels, L2VPNs, VLANs and IP addresses. `single_points_of_failure()` runs one simulation per articulation point, per power object and per single cable bridge.

`GraphCache` keeps one graph per process. It builds on first use and applies the changes read from `core.ObjectChange` before each request. `choose_update()` is the only place that decides between nothing, a references update, a curated rebuild and a full build. `Explorer.apply()` is the only change to a built graph; a change that fails halfway drops the graph. Only `describe()` and `mark_stale()` change the name state of a node.

`permissions.py` filters every answer and every drawing with the objects the user may view. The graph itself is built without a user.

## Conventions

- Use type annotations and dataclasses. Use `Enum` for closed sets of values.
- Keep the modules small and focused. `graph.py` builds, `impact.py` analyses, `simulation.py` simulates.
- Do not add a database model or a migration without a design discussion. The plugin is read-only on purpose.
- Add a test for every behavior change. The tests use the NetBox test case and the demo data.
- Update `docs/` and `DEMO.md` when a behavior or an output changes. Add a bullet to `CHANGELOG.md`.
- Keep `EDGE_CLASSES`, `LINK_MODELS`, `IGNORED_APPS`, `IGNORED_MODELS`, `CURATED_MODELS`, `SCHEMA_MODELS` and `FAILABLE_MODELS` in sync when a NetBox model or a plugin model is added.
- Do not add a CDN. `cytoscape.min.js` is vendored in `static/netbox_graph/`.
- Do not commit `.claude/` files. They are local settings.
- Do not create a git tag unless the user asks.

## Traps

- The editable install uses an absolute path. After a directory move, uninstall the old distribution and install the plugin again.
- The dev NetBox configuration is a symlink to `dev/configuration.py`. Re-point it after a directory move.
- The graph cache is per process. Restart `rqworker` after a code change. The dev server reloads itself.
- A change made outside NetBox, for example with SQL or a shell script, is not in `ObjectChange`. It waits for the next build, controlled by `graph_max_age`.
- A new curated model must be added to `CURATED_MODELS`. A new schema model must be added to `SCHEMA_MODELS`. Without it, the cache does not refresh the graph.
- The plugin uses NetBox internals: `_path`, `_site`, `get_default_template()`, `decompile_path_node()`, and the custom object link tables. Check them after a NetBox upgrade.
- The custom object link tables are not in the Django metadata. The plugin detects them from the `source`, `content_type_id` and `object_id` columns.
- The search fields read the NetBox search index. A model without a search index is not found from the search field. Its key still works in a URL.
- The Impact and Dependencies tabs are registered once, when NetBox starts. Restart NetBox after a plugin that adds models is installed.
- `collectstatic` is needed after a NetBox upgrade. The rack elevation reads its CSS from disk.
- Static files have no cache busting. After a CSS or JavaScript change, reload with the cache disabled.
- The single points of failure job stores its result in `Job.data`. The SPOF page filters the result with the user permissions, but a user with `core.view_job` can read the raw job data.
- The failure simulation is simple on purpose: a cluster survives while one host is up, an L2VPN is down below two terminations, and a degraded circuit is only a notice. Read `docs/limits.md` before you trust an answer.

## Versioning

`pyproject.toml` holds the version. `netbox_graph/__init__.py` reads it from the installed distribution metadata, with a source-checkout fallback. The changelog is in `CHANGELOG.md`. The repository has no remote.
