(function () {
  const source = document.getElementById("blast-radius-graph");
  const container = document.getElementById("blast-radius-canvas");
  if (!source || !container || typeof cytoscape === "undefined") {
    return;
  }
  const data = JSON.parse(source.textContent);

  const stateColors = { failed: "#d63939", down: "#f76707", degraded: "#f59f00", ok: "#74b816" };
  const layerColors = { physical: "#868e96", power: "#e8590c", virtualization: "#7048e8", services: "#1c7ed6" };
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
  };
  // The canvas does not inherit CSS, so the label colour is read from the current NetBox theme.
  const textColor = getComputedStyle(document.body).color;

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
        },
      },
      { selector: 'edge[layer = "physical"]', style: { "target-arrow-shape": "none" } },
    ],
    layout: { name: "cose", animate: false, padding: 20, nodeRepulsion: () => 12000 },
  });

  graph.on("tap", "node", (event) => {
    window.location.href = event.target.data("url");
  });
})();
