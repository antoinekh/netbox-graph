from netbox.plugins import PluginMenuItem

menu_items = (
    PluginMenuItem(link="plugins:netbox_graph:explorer", link_text="Dependency explorer", permissions=["dcim.view_device"]),
    PluginMenuItem(link="plugins:netbox_graph:spof", link_text="Single points of failure", permissions=["dcim.view_device"]),
    PluginMenuItem(link="plugins:netbox_graph:what_if", link_text="What if", permissions=["dcim.view_device"]),
)
