(function () {
  const source = document.getElementById("blast-radius-graph");
  const container = document.getElementById("blast-radius-canvas");
  if (!source || !container || typeof cytoscape === "undefined") {
    return;
  }
  const data = JSON.parse(source.textContent);

  const stateColors = {
    failed: "#d63939",
    down: "#f76707",
    degraded: "#f59f00",
    ok: "#74b816",
    source: "#d63939",
    target: "#ae3ec9",
    path: "#868e96",
    dependent: "#f76707",
    dependency: "#0ca678",
  };
  const layerColors = { physical: "#868e96", power: "#e8590c", virtualization: "#7048e8", services: "#1c7ed6", context: "#adb5bd" };
  const shapes = {
    "dcim.device": "round-rectangle",
    "circuits.circuit": "diamond",
    "circuits.providernetwork": "ellipse",
    "dcim.powerpanel": "triangle",
    "dcim.powerfeed": "triangle",
    "virtualization.cluster": "hexagon",
    "virtualization.virtualmachine": "ellipse",
    "vpn.tunnel": "star",
    "vpn.l2vpn": "star",
    "ipam.vlan": "tag",
    "ipam.ipaddress": "vee",
    "dcim.interface": "rectangle",
    "virtualization.vminterface": "rectangle",
  };
  // The canvas does not inherit CSS, so the label colours are read from the current NetBox theme.
  const textColor = getComputedStyle(document.body).color;
  const backgroundColor = getComputedStyle(document.body).backgroundColor;
  // Relationship names on every edge help on a small graph and clutter a big one.
  const showEdgeLabels = data.edges.length <= 40;

  const elements = [
    ...data.nodes.map((node) => ({ data: node })),
    ...data.edges.map((edge, index) => ({ data: { id: `edge-${index}`, ...edge } })),
  ];

  const graph = cytoscape({
    container: container,
    elements: elements,
    style: [
      {
        selector: "node",
        style: {
          label: "data(label)",
          color: textColor,
          "font-size": 10,
          "text-valign": "bottom",
          "text-margin-y": 4,
          width: 22,
          height: 22,
          shape: (node) => shapes[node.data("model")] || "ellipse",
          "background-color": (node) => stateColors[node.data("state")] || stateColors.ok,
        },
      },
      {
        selector: "edge",
        style: {
          width: 2,
          "curve-style": "bezier",
          "target-arrow-shape": "triangle",
          "arrow-scale": 0.7,
          "line-color": (edge) => layerColors[edge.data("layer")] || layerColors.physical,
          "target-arrow-color": (edge) => layerColors[edge.data("layer")] || layerColors.physical,
          label: showEdgeLabels ? "data(relation)" : "",
          "font-size": 8,
          color: textColor,
          "text-rotation": "autorotate",
          "text-background-color": backgroundColor,
          "text-background-opacity": 0.8,
        },
      },
      { selector: 'edge[layer = "physical"]', style: { "target-arrow-shape": "none" } },
      { selector: ".faded", style: { opacity: 0.12 } },
      {
        selector: "edge.highlighted",
        style: { width: 4, "line-color": "#d63939", "target-arrow-color": "#d63939", label: "data(relation)", "z-index": 10 },
      },
    ],
    // "tree" draws levels below the source, like a dependency view; failures keep a force layout.
    layout:
      container.dataset.layout === "tree"
        ? {
            name: "breadthfirst",
            roots: data.nodes.filter((node) => node.state === "source").map((node) => node.id),
            spacingFactor: 1.1,
            padding: 20,
          }
        : { name: "cose", animate: false, padding: 20, nodeRepulsion: () => 12000 },
  });

  graph.on("tap", "node", (event) => {
    window.location.href = event.target.data("url");
  });

  // The source's own interfaces are drawn as the source itself.
  const own = new Set(data.own || []);
  const drawn = (id) => (own.has(id) ? data.source : id);

  function highlight(path) {
    graph.elements().removeClass("highlighted").addClass("faded");
    const ids = path.map(drawn);
    ids.forEach((id) => graph.getElementById(id).removeClass("faded"));
    for (let index = 1; index < ids.length; index++) {
      graph
        .edges()
        .filter((edge) => {
          const ends = [edge.data("source"), edge.data("target")];
          return ends.includes(ids[index - 1]) && ends.includes(ids[index]);
        })
        .removeClass("faded")
        .addClass("highlighted");
    }
  }

  function clear() {
    graph.elements().removeClass("faded highlighted");
  }

  let selected = null;
  function bindRows() {
    document.querySelectorAll("[data-path]").forEach((row) => {
      row.style.cursor = "pointer";
      row.addEventListener("click", (event) => {
        if (event.target.closest("a")) {
          return;
        }
        document.querySelectorAll("[data-path].table-active").forEach((other) => other.classList.remove("table-active"));
        if (selected === row) {
          selected = null;
          clear();
          return;
        }
        selected = row;
        row.classList.add("table-active");
        highlight(row.dataset.path.split(","));
        container.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    });
  }

  // The script sits with the graph card, above the result tables, so the rows exist only once parsing ends.
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindRows);
  } else {
    bindRows();
  }
})();
