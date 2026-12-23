# User interface

| Page | URL | Content |
|------|-----|---------|
| Impact tab | `/<object>/impact/` on every model with a page, plugin models included | Filter bar (target types, layers, max depth, max results), change impact with the dependency graph, impacted assets with their paths, what the object depends on, contacts to notify; buttons to simulate a failure and to open the explorer |
| Dependencies tab | `/<object>/dependencies/` on every model with a page | Direct relations, in an impact column and a context column |
| Dependency explorer | `/plugins/graph/explorer/` | Dependencies mode and Path mode. The source and destination fields search every object of the graph as you type, custom objects included (`ERP (Application)`). A link can also give the source by its key: `?source=netbox_custom_objects.table1model:1` |
| What if | `/plugins/graph/what-if/?objects=<key>` | One search field across every object that can fail; select one or more objects and simulate their failure. The Impact tab and the SPOF page link to it with the object selected |
| Single points of failure | `/plugins/graph/single-points-of-failure/` | The result of the last background run: ranked list, filter by site, sort by devices, VMs or services, link to the simulation. The run time and the next run are shown, and a run that failed after the result; "Run now" (permission `core.add_job`) queues a run, one at a time even when two users click at the same moment. Only the last two results are kept; the older runs stay in the job list without their data |

A tab needs a URL route for its model; NetBox skips a tab without one. Custom object pages build their own routes, so they get no plugin tab: open a custom object in the explorer instead.

The explorer, the What if page and the SPOF page are in the Plugins menu, under NetBox Graph.

## The graph view

![Dependency explorer: the VMs and applications behind Scranton Feed A, with the path to the ERP application highlighted](explorer-graph.png)

The graph follows the Infrahub Graph Traversal view, inside the NetBox look:

- **Columns are hops.** The source sits in the middle. What it depends on is on the left, what a change impacts is on the right, one column per hop. A path reads from its start on the left to its end on the right. A failure spreads from the failed objects on the left. A hop with more than 12 objects wraps into several columns. The toolbar switches to top to bottom.
- **Each object is a card** with its name and its type. The border tells its role: changed or failed (red), impacted or down (orange), depends on (indigo), result (purple), degraded (yellow), healthy (green), on a path (grey). Only the source, a failed object and a single path end carry a badge.
- **Links are thin and neutral.** A link from a curated layer is solid, a reference is dashed, a context link is dotted.
- **The results are beside the graph**, each with its type and site. Select a result to highlight its path in the NetBox primary colour, with the relationship name on each link, and to zoom to it. The list then shows the steps of the path. Filter the list by name. A row of the result tables below the graph does the same.
- **Select an object** in the graph to highlight the path to it, or its direct links when it is not a result. A second click on the selected result or object, or a click on the background, clears the selection. Double-click it, or use the open button of the toolbar, to open its page.
- **Toolbar:** zoom out, fit, zoom in, direction, every relationship name, open the selected object.
- A large answer starts on the source at a zoom where the names are at least 11 px, instead of a frame of dots. Fit shows everything.
- The cards of one column have the same width, so their edges line up. Drawn top to bottom, each card keeps its own width.
- The view follows the NetBox light and dark themes. Motion follows the reduced motion setting of the system.

How it is built: [Cytoscape.js](https://js.cytoscape.org/) 3.30.4, vendored in the plugin static files (no CDN), draws the links and handles zoom and pan. The cards are HTML elements in a layer that follows the Cytoscape viewport, so their text stays sharp at any zoom and takes the NetBox fonts and colours from CSS. The layout is computed in `graph.js`: a breadth-first search gives the column of each object, and a few barycenter sweeps order each column to reduce crossings. There is no PNG export: a canvas export would lose the HTML cards.

## Permissions

The analyses run on all NetBox data, so the answer is correct. Every page and endpoint then shows only the objects the user may view, with NetBox object permissions (`restrict(user, "view")`). A model without object permissions, such as a port mapping, uses the view permission of its model. A path step that the user may not view is shown as a hidden object, so the path keeps its length, and its links do not name their ports. The same goes for an object named in the reason of a failure or of a contact to notify: "no power (fed by hidden object)". The tabs need the view permission of their model; the plugin pages need `dcim.view_device`.

The search fields use the NetBox search index (the search bar of NetBox): one query for every type, and the same matches, a name, an IP address, a circuit ID or a custom field value marked for search. An object appears there after NetBox has indexed it, which it does when the change is saved.
