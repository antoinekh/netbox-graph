from netbox.plugins import PluginMenuItem

menu_items = (
    PluginMenuItem(link="plugins:netbox_blast_radius:explorer", link_text="Dependency explorer", permissions=["dcim.view_device"]),
    PluginMenuItem(link="plugins:netbox_blast_radius:spof", link_text="Single points of failure", permissions=["dcim.view_device"]),
    PluginMenuItem(link="plugins:netbox_blast_radius:what_if", link_text="What if", permissions=["dcim.view_device"]),
)
