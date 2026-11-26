from dataclasses import dataclass

from netbox.plugins import get_plugin_config

PLUGIN_NAME = "netbox_graph"


@dataclass(frozen=True)
class Settings:
    root_roles: tuple[str, ...]
    root_provider_networks: bool
    root_circuit_types: tuple[str, ...]
    role_tiers: tuple[str, ...]
    reference_excluded_models: frozenset[str]
    default_max_results: int | None
    graph_max_age: int
    graph_max_changes: int
    spof_interval: int


def get_settings() -> Settings:
    return Settings(
        root_roles=tuple(get_plugin_config(PLUGIN_NAME, "root_roles")),
        root_provider_networks=get_plugin_config(PLUGIN_NAME, "root_provider_networks"),
        root_circuit_types=tuple(get_plugin_config(PLUGIN_NAME, "root_circuit_types")),
        role_tiers=tuple(get_plugin_config(PLUGIN_NAME, "role_tiers")),
        reference_excluded_models=frozenset(get_plugin_config(PLUGIN_NAME, "reference_excluded_models")),
        default_max_results=get_plugin_config(PLUGIN_NAME, "default_max_results") or None,
        graph_max_age=get_plugin_config(PLUGIN_NAME, "graph_max_age"),
        graph_max_changes=get_plugin_config(PLUGIN_NAME, "graph_max_changes"),
        spof_interval=get_plugin_config(PLUGIN_NAME, "spof_interval"),
    )
