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
        # Device roles that traffic must be able to reach.
        "root_roles": ["core-switch"],
        # Provider networks (an MPLS cloud, a transit) are roots too: a branch is up while it reaches its WAN.
        "root_provider_networks": True,
        # Circuits of these types lead to a network that is not modeled (the Internet), so they are roots too.
        "root_circuit_types": ["internet"],
        # Fallback for a site that reaches no root: its devices of the first role found in this list become roots.
        "role_tiers": ["core-switch", "router", "distribution-switch", "tor-switch", "access-switch"],
        # Models left out of the references layer: a journal entry or a picture is about an object, not a dependent of it.
        "reference_excluded_models": ["extras.journalentry", "extras.imageattachment"],
        # Results kept when a page, the API or the command gives no max results; 0 there means no limit.
        "default_max_results": 200,
    }


config = BlastRadiusConfig
