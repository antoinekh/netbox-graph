from netbox.plugins import PluginConfig


class BlastRadiusConfig(PluginConfig):
    name = "netbox_blast_radius"
    verbose_name = "Blast Radius"
    description = "What breaks if this object fails, and what does it depend on"
    version = "0.1.0"
    base_url = "blast-radius"
    min_version = "4.7.0"
    max_version = "4.7.99"
    default_settings = {
        "root_roles": [],
    }


config = BlastRadiusConfig
