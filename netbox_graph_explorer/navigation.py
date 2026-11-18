from netbox.plugins import PluginMenuItem

menu_items = (
    PluginMenuItem(link="plugins:netbox_graph_explorer:explorer", link_text="Dependency explorer", permissions=["dcim.view_device"]),
    PluginMenuItem(link="plugins:netbox_graph_explorer:spof", link_text="Single points of failure", permissions=["dcim.view_device"]),
    PluginMenuItem(link="plugins:netbox_graph_explorer:what_if", link_text="What if", permissions=["dcim.view_device"]),
)
