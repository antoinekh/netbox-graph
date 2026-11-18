from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as distribution_version
from typing import ClassVar

from netbox.plugins import PluginConfig

# The installed distribution metadata is the single source; the fallback covers a source checkout.
try:
    __version__ = distribution_version("netbox-graph")
except PackageNotFoundError:
    __version__ = "0.1.0"


class NetBoxGraphConfig(PluginConfig):
    name = "netbox_graph"
    verbose_name = "NetBox Graph"
    description = "Explore NetBox as a graph: dependencies, the impact of a change, the effect of a failure"
    version = __version__
    base_url = "graph"
    min_version = "4.7.0"
    max_version = "4.7.99"
    default_settings: ClassVar[dict[str, object]] = {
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
        # The graph is built once per process and updated from the change log; it is built again after this many
        # seconds (to catch changes that are not logged, such as a shell script) or after this many changes at once.
        "graph_max_age": 3600,
        "graph_max_changes": 500,
        # Minutes between two runs of the single points of failure job (the job also runs on demand from its page).
        "spof_interval": 60,
    }

    def ready(self):
        super().ready()
        # The job registers itself as a NetBox system job; the rqworker command schedules it.
        from . import jobs  # noqa: F401


config = NetBoxGraphConfig
