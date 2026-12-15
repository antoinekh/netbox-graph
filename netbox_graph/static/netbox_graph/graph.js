function drawNetBoxGraph() {
  const source = document.getElementById("netbox-graph-data");
  const root = document.querySelector("[data-netbox-graph]");
  if (!source || !root || typeof cytoscape === "undefined") {
    return;
  }
  const data = JSON.parse(source.textContent);
  const stage = root.querySelector(".nbg-stage");
  const container = root.querySelector(".nbg-canvas");
  const cardLayer = root.querySelector(".nbg-cards");
  const legend = root.querySelector(".nbg-legend");
  const toolbar = root.querySelector(".nbg-toolbar");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // A failure spreads along links that have no direction, so its graph has no arrows.
  const directed = root.dataset.layout !== "force";
  // Upstream to the left of the source and downstream to the right; a path reads from its start to its end.
  const levelByDirection = root.dataset.layout === "tree";
  const BADGE_STATES = ["source", "failed"];
  // A single target (the end of a path) is marked too; many targets would only repeat the legend.
  if (data.nodes.filter((node) => node.state === "target").length === 1) {
    BADGE_STATES.push("target");
  }
  const LINE_STYLES = { references: "dashed", context: "dotted" };
  const FIT_PADDING = 48;
  const MAX_FIT_ZOOM = 1.15;
  // The card names are 13 px: below this zoom they show under 11 px and cannot be read.
  const MIN_READABLE_ZOOM = 0.85;
  const MAX_ZOOM = 2.5;
  // A hop with many objects wraps into several narrow columns, so a wide screen is used instead of a tall one.
  const MAX_PER_COLUMN = 12;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  }

  function capitalize(text) {
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
  }

  //
  // Cards: real HTML above the canvas, so the text stays sharp and follows the NetBox theme
  //

  const badgeLabels = {};
  legend.querySelectorAll(".nbg-chip[data-state]").forEach((chip) => {
    badgeLabels[chip.dataset.state] = chip.textContent.trim();
  });

  const cards = new Map();
  const natural = new Map();
  const sizes = new Map();
  data.nodes.forEach((node) => {
    const card = element("div", "nbg-card", "");
    card.dataset.state = node.state;
    if (BADGE_STATES.includes(node.state) && badgeLabels[node.state]) {
      card.append(element("span", "nbg-badge", badgeLabels[node.state]));
    }
    card.append(element("div", "nbg-card-name", node.label), element("div", "nbg-card-type", capitalize(node.type)));
    cardLayer.append(card);
    cards.set(node.id, card);
  });
  cards.forEach((card, id) => {
    // A width set to the rounded-down offsetWidth is a fraction of a pixel too small and ellipsizes the name.
    const box = card.getBoundingClientRect();
    natural.set(id, { w: Math.ceil(box.width), h: Math.ceil(box.height) });
  });

  //
  // Layout: one column per hop from the source; what it depends on to the left, what it impacts to the right
  //

  const neighbours = { out: new Map(), into: new Map(), both: new Map() };
  data.nodes.forEach((node) => Object.values(neighbours).forEach((map) => map.set(node.id, [])));
  const edges = data.edges.filter((edge) => cards.has(edge.source) && cards.has(edge.target));
  edges.forEach((edge) => {
    neighbours.out.get(edge.source).push(edge.target);
    neighbours.into.get(edge.target).push(edge.source);
    neighbours.both.get(edge.source).push(edge.target);
    neighbours.both.get(edge.target).push(edge.source);
  });

  function levels() {
    let roots = data.nodes.filter((node) => node.state === "source").map((node) => node.id);
    if (!roots.length) {
      roots = data.nodes.filter((node) => node.state === "failed").map((node) => node.id);
    }
    if (!roots.length) {
      roots = [data.nodes[0].id];
    }
    const level = new Map(roots.map((id) => [id, 0]));
    const order = [...roots];

    // `step` 0 means "one more hop away from the source, on the side of the object it comes from".
    function spread(starts, links, step) {
      let frontier = [...starts];
      while (frontier.length) {
        const next = [];
        frontier.forEach((id) => {
          links.get(id).forEach((other) => {
            if (!level.has(other)) {
              const from = level.get(id);
              level.set(other, step === 0 ? from + (from < 0 ? -1 : 1) : from + step);
              order.push(other);
              next.push(other);
            }
          });
        });
        frontier = next;
      }
    }

    if (levelByDirection) {
      spread(roots, neighbours.out, 1);
      spread(roots, neighbours.into, -1);
    }
    // Links without a usable direction, and other components, hang off their nearest placed object.
    let pending = data.nodes.filter((node) => !level.has(node.id));
    while (pending.length) {
      spread([...level.keys()], neighbours.both, 0);
      pending = data.nodes.filter((node) => !level.has(node.id));
      if (pending.length) {
        level.set(pending[0].id, 0);
        order.push(pending[0].id);
      }
    }
    return { level, order };
  }

  const { level, order } = levels();
  const columns = new Map();
  order.forEach((id) => {
    const key = level.get(id);
    if (!columns.has(key)) {
      columns.set(key, []);
    }
    columns.get(key).push(id);
  });
  const columnKeys = [...columns.keys()].sort((a, b) => a - b);

  // A few barycenter sweeps put each object next to its neighbours, which removes most crossings.
  const rank = new Map();
  columnKeys.forEach((key) => columns.get(key).forEach((id, index) => rank.set(id, index)));
  for (let sweep = 0; sweep < 4; sweep++) {
    const sequence = sweep % 2 === 0 ? columnKeys : [...columnKeys].reverse();
    sequence.forEach((key, position) => {
      if (position === 0) {
        return;
      }
      const previous = sequence[position - 1];
      const column = columns.get(key);
      const score = new Map(
        column.map((id) => {
          const linked = neighbours.both.get(id).filter((other) => level.get(other) === previous);
          return [id, linked.length ? linked.reduce((sum, other) => sum + rank.get(other), 0) / linked.length : rank.get(id)];
        }),
      );
      column.sort((a, b) => score.get(a) - score.get(b));
      column.forEach((id, index) => rank.set(id, index));
    });
  }

  // The columns of the drawing: one per hop, or several when a hop holds more than MAX_PER_COLUMN objects.
  function columnSlices() {
    const slices = [];
    columnKeys.forEach((key) => {
      const hop = columns.get(key);
      const count = Math.ceil(hop.length / MAX_PER_COLUMN);
      const perColumn = Math.ceil(hop.length / count);
      for (let part = 0; part < count; part++) {
        slices.push({ ids: hop.slice(part * perColumn, (part + 1) * perColumn), firstOfHop: part === 0 });
      }
    });
    return slices;
  }

  function sizeCards(vertical) {
    // A column of cards shares its widest width so the edges line up; side by side in a row, each card keeps its own.
    columnSlices().forEach(({ ids }) => {
      const widest = Math.max(...ids.map((id) => natural.get(id).w));
      ids.forEach((id) => {
        const w = vertical ? natural.get(id).w : widest;
        sizes.set(id, { w, h: natural.get(id).h });
        cards.get(id).style.width = `${w}px`;
      });
    });
  }

  function positions(vertical) {
    const result = new Map();
    const gapBetweenHops = vertical ? 72 : 104;
    const gapWithinHop = vertical ? 28 : 36;
    const gapAcross = vertical ? 16 : 20;
    let along = 0;
    let previousExtent = 0;
    columnSlices().forEach(({ ids: column, firstOfHop }, index) => {
      const extent = Math.max(...column.map((id) => (vertical ? sizes.get(id).h : sizes.get(id).w)));
      const gap = firstOfHop ? gapBetweenHops : gapWithinHop;
      along += index === 0 ? 0 : previousExtent / 2 + gap + extent / 2;
      previousExtent = extent;
      const across = column.map((id) => (vertical ? sizes.get(id).w : sizes.get(id).h));
      let cursor = -(across.reduce((sum, size) => sum + size, 0) + gapAcross * (column.length - 1)) / 2;
      column.forEach((id, row) => {
        const center = cursor + across[row] / 2;
        cursor += across[row] + gapAcross;
        result.set(id, vertical ? { x: center, y: along } : { x: along, y: center });
      });
    });
    return result;
  }

  //
  // Canvas: edges, zoom and pan
  //

  function cssColor(name, fallback) {
    // Cytoscape does not read every CSS colour syntax, so a 2D context normalizes it first.
    const value = getComputedStyle(root).getPropertyValue(name).trim() || fallback;
    const context = document.createElement("canvas").getContext("2d");
    context.fillStyle = fallback;
    context.fillStyle = value;
    return context.fillStyle;
  }

  // "horizontal": hops are columns, left to right; "vertical": hops are rows, top to bottom.
  let direction = "horizontal";

  function graphStyle() {
    const line = cssColor("--tblr-secondary", "#6b7280");
    const highlight = cssColor("--tblr-primary", "#00857d");
    const surface = cssColor("--tblr-bg-surface", "#ffffff");
    const font = getComputedStyle(root).fontFamily;
    return [
      {
        selector: "node",
        style: {
          width: "data(w)",
          height: "data(h)",
          shape: "round-rectangle",
          "background-opacity": 0,
          "border-width": 0,
          "overlay-opacity": 0,
        },
      },
      {
        selector: "edge",
        style: {
          width: 1.25,
          "line-color": line,
          "line-opacity": 0.55,
          "target-arrow-color": line,
          "target-arrow-shape": directed ? "triangle" : "none",
          "arrow-scale": 0.7,
          "curve-style": "round-taxi",
          "taxi-direction": direction,
          "taxi-turn": "50%",
          "taxi-radius": 10,
          "overlay-opacity": 0,
          "font-family": font,
          "font-size": 10,
          color: line,
          "text-background-color": surface,
          "text-background-opacity": 1,
          "text-background-shape": "round-rectangle",
          "text-background-padding": 3,
          "text-border-width": 1,
          "text-border-color": line,
          "text-border-opacity": 0.4,
        },
      },
      { selector: "edge.is-back", style: { "curve-style": "bezier", "control-point-step-size": 60 } },
      { selector: 'edge[layer = "references"]', style: { "line-style": "dashed", "line-dash-pattern": [5, 4] } },
      { selector: 'edge[layer = "context"]', style: { "line-style": "dotted" } },
      { selector: "edge.with-label", style: { label: "data(relation)" } },
      {
        selector: "edge.is-faded",
        style: { "line-opacity": 0.12, "text-opacity": 0.2, "text-background-opacity": 0.2, "text-border-opacity": 0.1 },
      },
      {
        selector: "edge.is-on-path",
        style: {
          width: 2.25,
          "line-color": highlight,
          "line-opacity": 1,
          "target-arrow-color": highlight,
          label: "data(relation)",
          color: highlight,
          "text-border-color": highlight,
          "text-border-opacity": 1,
          "z-index": 10,
        },
      },
    ];
  }

  sizeCards(direction === "vertical");
  const initial = positions(direction === "vertical");
  const graph = cytoscape({
    container: container,
    elements: [
      ...data.nodes.map((node) => ({
        data: { ...node, w: sizes.get(node.id).w, h: sizes.get(node.id).h },
        position: initial.get(node.id),
      })),
      ...edges.map((edge, index) => ({
        data: { id: `edge-${index}`, ...edge },
        classes: levelByDirection && level.get(edge.target) <= level.get(edge.source) ? "is-back" : "",
      })),
    ],
    layout: { name: "preset" },
    style: graphStyle(),
    minZoom: 0.08,
    maxZoom: MAX_ZOOM,
    autoungrabify: true,
    boxSelectionEnabled: false,
  });

  function placeCard(node) {
    const position = node.position();
    const size = sizes.get(node.id());
    const card = cards.get(node.id());
    card.style.left = `${position.x - size.w / 2}px`;
    card.style.top = `${position.y - size.h / 2}px`;
  }

  function syncViewport() {
    const pan = graph.pan();
    const zoom = graph.zoom();
    cardLayer.style.transform = `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`;
    // The dot grid moves with the drawing, so the graph reads as one surface.
    stage.style.backgroundSize = `${18 * zoom}px ${18 * zoom}px`;
    stage.style.backgroundPosition = `${pan.x}px ${pan.y}px`;
  }

  graph.nodes().forEach(placeCard);
  graph.on("position", "node", (event) => placeCard(event.target));
  graph.on("viewport", syncViewport);

  function fit(elements, animate) {
    graph.maxZoom(MAX_FIT_ZOOM);
    const restore = () => graph.maxZoom(MAX_ZOOM);
    if (animate && !reducedMotion) {
      graph.animate({ fit: { eles: elements, padding: FIT_PADDING }, duration: 320, easing: "ease-in-out-cubic", complete: restore });
    } else {
      graph.fit(elements, FIT_PADDING);
      restore();
    }
  }

  function overview() {
    fit(graph.elements(), false);
    // A large answer would fit as unreadable dots: start readable, on the source, and let the user pan.
    const start = graph.nodes().filter((node) => ["source", "failed"].includes(node.data("state")));
    if (graph.zoom() < MIN_READABLE_ZOOM && start.length) {
      graph.zoom(MIN_READABLE_ZOOM);
      graph.center(start);
    }
  }

  overview();
  syncViewport();

  //
  // Legend of the link styles present in this graph
  //

  const layers = new Set(edges.map((edge) => edge.layer));
  [
    ["solid", "Cable, power, cluster or service", [...layers].some((layer) => !LINE_STYLES[layer])],
    ["dashed", "Reference", layers.has("references")],
    ["dotted", "Context", layers.has("context")],
  ].forEach(([style, label, present]) => {
    if (present) {
      const chip = element("span", "nbg-chip nbg-line", label);
      chip.dataset.line = style;
      legend.append(chip);
    }
  });

  //
  // Selection: nothing, a path from the source (a result row, or the object at its end), or one object with its
  // direct links. Every click asks for a target selection; `setSelection` is the only writer and draws it.
  //

  const own = new Set(data.own || []);
  const drawn = (id) => (own.has(id) ? data.source : id);
  const rows = [...document.querySelectorAll("[data-path]")];
  const openButton = toolbar.querySelector('[data-action="open"]');
  const NOTHING = { kind: "none", selected: null };
  let selection = NOTHING;

  function markRows(path) {
    rows.forEach((row) => {
      const active = row.dataset.path === path;
      row.classList.toggle(row.tagName === "TR" ? "table-active" : "is-active", active);
      const steps = row.querySelector(".nbg-steps");
      if (steps) {
        steps.hidden = !active;
        row.querySelector(".nbg-row-main").setAttribute("aria-expanded", String(active));
      }
    });
  }

  function drawnPath(path) {
    return path.split(",").map(drawn).filter((id, index, all) => cards.has(id) && all.indexOf(id) === index);
  }

  function linksAlong(path) {
    let links = graph.collection();
    for (let index = 1; index < path.length; index++) {
      links = links.union(
        graph.edges().filter((edge) => {
          const ends = [edge.data("source"), edge.data("target")];
          return ends.includes(path[index - 1]) && ends.includes(path[index]);
        }),
      );
    }
    return links;
  }

  function isCurrent(target) {
    return target.kind === selection.kind && (target.kind === "path" ? target.path === selection.path : target.id === selection.id);
  }

  function setSelection(target) {
    // A path with no drawn object cannot be shown.
    const path = target.kind === "path" ? drawnPath(target.path) : [];
    if (target.kind === "path" && path.length === 0) {
      target = NOTHING;
    }
    let focus = null;
    if (target.kind === "path") {
      focus = { ids: new Set(path), links: linksAlong(path) };
    } else if (target.kind === "node") {
      const neighbourhood = graph.getElementById(target.id).closedNeighborhood();
      focus = { ids: new Set(neighbourhood.nodes().map((node) => node.id())), links: neighbourhood.edges() };
    }
    const selected = target.kind === "path" ? target.focus || path[path.length - 1] : target.kind === "node" ? target.id : null;
    selection = { ...target, selected };

    cards.forEach((card, id) => {
      card.classList.toggle("is-faded", Boolean(focus) && !focus.ids.has(id));
      card.classList.toggle("is-selected", id === selected);
    });
    graph.edges().removeClass("is-on-path").toggleClass("is-faded", Boolean(focus));
    if (focus) {
      focus.links.removeClass("is-faded").addClass("is-on-path");
    }
    markRows(target.kind === "path" ? target.path : null);
    const node = selected ? graph.getElementById(selected) : null;
    openButton.disabled = !(node && node.data("url"));
    if (target.kind === "path") {
      fit(focus.links.union(graph.collection(path.map((id) => graph.getElementById(id)))), true);
    }
  }

  // A second click on what is selected clears the selection.
  function request(target) {
    setSelection(isCurrent(target) ? NOTHING : target);
  }

  rows.forEach((row) => {
    const trigger = row.querySelector(".nbg-row-main") || row;
    if (row.tagName === "TR") {
      row.style.cursor = "pointer";
    }
    trigger.addEventListener("click", (event) => {
      if (event.target.closest("a")) {
        return;
      }
      request({ kind: "path", path: row.dataset.path });
      if (row.tagName === "TR") {
        stage.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "nearest" });
      }
    });
  });

  graph.on("tap", "node", (event) => {
    const id = event.target.id();
    // An object at the end of a result shows that result; any other object shows its direct links.
    const row = rows.find((candidate) => candidate.tagName !== "TR" && drawn(candidate.dataset.path.split(",").pop()) === id);
    request(row ? { kind: "path", path: row.dataset.path, focus: id } : { kind: "node", id });
    if (row) {
      row.scrollIntoView({ block: "nearest" });
    }
  });

  graph.on("dbltap", "node", (event) => {
    if (event.target.data("url")) {
      window.location.href = event.target.data("url");
    }
  });

  graph.on("tap", (event) => {
    if (event.target === graph) {
      setSelection(NOTHING);
    }
  });

  const filter = root.querySelector("[data-panel-filter]");
  if (filter) {
    filter.addEventListener("input", () => {
      const text = filter.value.trim().toLowerCase();
      root.querySelectorAll(".nbg-row").forEach((row) => {
        row.hidden = Boolean(text) && !row.dataset.name.includes(text);
      });
    });
  }

  //
  // Toolbar
  //

  function zoomBy(factor) {
    const target = { level: graph.zoom() * factor, renderedPosition: { x: container.clientWidth / 2, y: container.clientHeight / 2 } };
    if (reducedMotion) {
      graph.zoom(target);
    } else {
      graph.animate({ zoom: target, duration: 160 });
    }
  }

  const actions = {
    "zoom-in": () => zoomBy(1.25),
    "zoom-out": () => zoomBy(0.8),
    fit: () => fit(graph.elements(), true),
    direction: (button) => setDirection(direction === "vertical" ? "horizontal" : "vertical", button),
    labels: (button) => setLabels(button.getAttribute("aria-pressed") !== "true", button),
    open: () => {
      const node = selection.selected ? graph.getElementById(selection.selected) : null;
      if (node && node.data("url")) {
        window.location.href = node.data("url");
      }
    },
  };

  function setDirection(target, button) {
    direction = target;
    const vertical = direction === "vertical";
    sizeCards(vertical);
    graph.nodes().forEach((node) => node.data("w", sizes.get(node.id()).w));
    const next = positions(vertical);
    graph.style(graphStyle());
    graph.maxZoom(MAX_FIT_ZOOM);
    graph
      .layout({
        name: "preset",
        positions: (node) => next.get(node.id()),
        animate: !reducedMotion,
        animationDuration: 320,
        fit: true,
        padding: FIT_PADDING,
        stop: () => graph.maxZoom(MAX_ZOOM),
      })
      .run();
    const label = vertical ? "Draw left to right" : "Draw top to bottom";
    button.title = label;
    button.setAttribute("aria-label", label);
    button.querySelector("i").className = `mdi ${vertical ? "mdi-arrow-right" : "mdi-arrow-down"}`;
  }

  function setLabels(shown, button) {
    button.setAttribute("aria-pressed", String(shown));
    graph.edges().toggleClass("with-label", shown);
  }

  toolbar.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action]");
    if (button && !button.disabled) {
      actions[button.dataset.action](button);
    }
  });

  // The edges are drawn on a canvas, so a theme switch must restyle them; the cards follow through CSS.
  new MutationObserver(() => graph.style(graphStyle())).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-bs-theme"],
  });
}

// The result tables come after the graph in the page, and the card sizes need the NetBox font.
(function () {
  const start = () => (document.fonts ? document.fonts.ready : Promise.resolve()).then(drawNetBoxGraph);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
