from circuits.models import Circuit, ProviderNetwork
from dcim.models import Cable, Device, PowerFeed, PowerPanel
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import models

from ...graph import build_graph
from ...relations import EdgeClass, discover_relations
from ...simulation import ImpactReport, simulate_failure, single_points_of_failure

# An object is named `<prefix>:<name>`; a bare name is a device.
PREFIXES: dict[str, tuple[type[models.Model], str]] = {
    "device": (Device, "name"),
    "panel": (PowerPanel, "name"),
    "feed": (PowerFeed, "name"),
    "circuit": (Circuit, "cid"),
    "network": (ProviderNetwork, "name"),
    "cable": (Cable, "pk"),
}


class Command(BaseCommand):
    help = "Print what breaks if the given objects fail, the dependencies of an object, or the single points of failure"

    def add_arguments(self, parser) -> None:
        parser.add_argument("objects", nargs="*", help="device names, or prefix:name with prefix in " + ", ".join(PREFIXES))
        parser.add_argument("--dependencies", action="store_true", help="list what the (single) object is linked to")
        parser.add_argument("--spof", action="store_true", help="list the single points of failure")
        parser.add_argument("--site", help="with --spof, keep only this site")

    def handle(self, *args, **options) -> None:
        if options["spof"]:
            self.print_spofs(options["site"])
        elif options["dependencies"]:
            if len(options["objects"]) != 1:
                raise CommandError("--dependencies takes exactly one object")
            self.print_dependencies(self.resolve(options["objects"][0]))
        elif options["objects"]:
            self.print_report(simulate_failure([self.resolve(name) for name in options["objects"]]))
        else:
            raise CommandError("give at least one object, or --spof")

    def resolve(self, name: str) -> models.Model:
        prefix, _, value = name.rpartition(":") if name.split(":")[0] in PREFIXES else ("device", "", name)
        model, field = PREFIXES[prefix]
        try:
            return model.objects.get(**{field: value})
        except (model.DoesNotExist, model.MultipleObjectsReturned, ValueError) as error:
            raise CommandError(f"{model._meta.verbose_name} {value!r}: {error}") from error

    def print_report(self, report: ImpactReport) -> None:
        self.stdout.write(self.style.MIGRATE_HEADING("Failed: " + ", ".join(impact.name for impact in report.failed)))
        groups = report.groups()
        if not groups:
            self.stdout.write("No impact: every other object keeps a path to a root.")
        for layer, by_model in groups.items():
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{layer.value.title()}"))
            for model, impacts in by_model.items():
                self.stdout.write(f"  {apps.get_model(model)._meta.verbose_name_plural} ({len(impacts)})")
                for impact in impacts:
                    site = f" [{impact.site}]" if impact.site else ""
                    self.stdout.write(f"    {impact.state.value:8} {impact.name}{site}: {impact.reason}")

    def print_dependencies(self, obj: models.Model) -> None:
        relations = discover_relations(obj)
        self.stdout.write(self.style.MIGRATE_HEADING(f"Dependencies of {obj._meta.verbose_name} {obj}"))
        for edge_class in EdgeClass:
            selected = [relation for relation in relations if relation.edge_class == edge_class]
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{edge_class.value.title()} ({len(selected)})"))
            for relation in sorted(selected, key=lambda r: (r.kind.value, r.label, str(r.obj))):
                via = f" (via {relation.via})" if relation.via else ""
                self.stdout.write(f"  {relation.kind.value:16} {relation.label:28} {relation.obj._meta.verbose_name}: {relation.obj}{via}")

    def print_spofs(self, site: str | None) -> None:
        spofs = single_points_of_failure(build_graph())
        if site:
            spofs = [spof for spof in spofs if site in spof.site.split(", ")]
        self.stdout.write(f"{'devices':>7} {'VMs':>4} {'services':>8}  {'kind':<18} {'site':<34} object")
        for spof in spofs:
            self.stdout.write(f"{spof.impacted_devices:>7} {spof.impacted_vms:>4} {spof.impacted_services:>8}  {spof.kind:<18} {spof.site:<34} {spof.name}")
