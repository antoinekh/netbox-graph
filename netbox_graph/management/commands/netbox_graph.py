from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.core.management.base import BaseCommand, CommandError
from django.db import models

from ...graph import build_graph
from ...impact import (
    ChangeImpact,
    Connection,
    Explorer,
    ImpactedAsset,
    Limits,
    LinkKind,
    group_title,
    max_results_from,
    resolve_layers,
    resolve_types,
)
from ...relations import EdgeClass, discover_relations
from ...simulation import ImpactReport, simulate_failure, single_points_of_failure


class Command(BaseCommand):
    help = "Print what a change on an object impacts, what breaks if objects fail, how two objects are linked, or the SPOFs"

    def add_arguments(self, parser) -> None:
        parser.add_argument("objects", nargs="*", help="device names, type:name (site:DM-Scranton) or app_label.model:pk (dcim.site:3)")
        parser.add_argument("--max-depth", "--hops", dest="hops", type=int, help="stop after this many hops (default: no limit)")
        parser.add_argument("--max-results", type=int, help="keep only the closest results (default: the default_max_results setting, 200; 0: no limit)")
        parser.add_argument("--types", help="keep only these types, comma-separated: tunnel,ipaddress or vpn.tunnel")
        parser.add_argument("--layers", help="follow only these layers, comma-separated: physical,power,virtualization,services,references")
        parser.add_argument("--failure", action="store_true", help="simulate the failure of the objects (redundancy-aware)")
        parser.add_argument("--path", action="store_true", help="show how the two objects are linked")
        parser.add_argument("--all-paths", action="store_true", help="with --path, list every path within --hops, not only the shortest")
        parser.add_argument("--relations", action="store_true", help="list the direct relations of the object")
        parser.add_argument("--spof", action="store_true", help="list the single points of failure")
        parser.add_argument("--site", help="with --spof, keep only this site")

    def handle(self, *args, **options) -> None:
        # The analyses raise ValueError for an object they cannot use, such as a port without a cable.
        try:
            self.answer(options)
        except ValueError as error:
            raise CommandError(str(error)) from error

    def answer(self, options: dict) -> None:
        objects = [self.resolve(name) for name in options["objects"]]
        if options["spof"]:
            self.print_spofs(options["site"])
        elif options["failure"] and objects:
            self.print_report(simulate_failure(objects))
        elif options["path"]:
            if len(objects) != 2:
                raise CommandError("--path takes exactly two objects")
            self.print_connection(Explorer().paths_between(*objects, max_hops=options["hops"] or 10, shortest_only=not options["all_paths"]))
        elif len(objects) == 1:
            if options["relations"]:
                self.print_relations(objects[0])
            else:
                limits = Limits(
                    options["hops"],
                    max_results_from(options["max_results"]),
                    resolve_types((options["types"] or "").split(",")),
                    resolve_layers((options["layers"] or "").split(",")),
                )
                self.print_change_impact(Explorer().change_impact(objects[0], limits))
        else:
            raise CommandError("give one object (change impact), objects with --failure, two with --path, or --spof")

    def resolve(self, name: str) -> models.Model:
        """`<type>:<name>` or `<type>:<pk>`, with the type names of `--types`; a bare name is a device."""
        prefix, separator, value = name.partition(":")
        if not separator:
            prefix, value = "device", name
        try:
            (label,) = resolve_types([prefix])
        except ValueError as error:
            raise CommandError(str(error)) from error
        model = apps.get_model(label)
        # A circuit ID or a device name can be all digits, so the name is tried before the primary key.
        lookups = [{field: value} for field in self.lookup_fields(model)]
        if value.isdigit():
            lookups.append({"pk": value})
        for lookup in lookups:
            matches = list(model.objects.filter(**lookup)[:2])
            if len(matches) > 1:
                raise CommandError(f"{model._meta.verbose_name} {value!r} matches more than one object")
            if matches:
                return matches[0]
        raise CommandError(f"{model._meta.verbose_name} {value!r} does not exist")

    @staticmethod
    def lookup_fields(model: type[models.Model]) -> list[str]:
        """The first of `name`, `slug` (device types) or `cid` (circuits) that the model has."""
        for name in ("name", "slug", "cid"):
            try:
                model._meta.get_field(name)
            except FieldDoesNotExist:
                continue
            return [name]
        return []

    def print_report(self, report: ImpactReport) -> None:
        self.stdout.write(self.style.MIGRATE_HEADING("Failed: " + ", ".join(impact.name for impact in report.failed)))
        groups = report.groups()
        if not groups:
            self.stdout.write("No impact: every other object keeps a path to a root.")
        for layer, by_model in groups.items():
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{layer.value.title()}"))
            for model, impacts in by_model.items():
                self.stdout.write(f"  {group_title(model)} ({len(impacts)})")
                for impact in impacts:
                    site = f" [{impact.site}]" if impact.site else ""
                    self.stdout.write(f"    {impact.state.value:8} {impact.name}{site}: {impact.reason}")

    def print_assets(self, title: str, impact: ChangeImpact, items: list[ImpactedAsset], truncated: bool) -> None:
        limited = ", limited to the max results" if truncated else ""
        self.stdout.write(self.style.MIGRATE_HEADING(f"\n{title} ({len(items)}{limited})"))
        for group_name, group in impact.groups(items):
            self.stdout.write(f"  {group_name} ({len(group)})")
            for item in group:
                path = " > ".join(step.asset.name for step in item.path[:-1])
                via = f"   via {path}" if path else ""
                self.stdout.write(f"    {item.hops}  {item.asset.name}{via}")

    def print_change_impact(self, impact: ChangeImpact) -> None:
        self.stdout.write(self.style.MIGRATE_HEADING(f"Change on {impact.source.verbose_name} {impact.source.name}"))
        self.print_assets("Impacted by the change", impact, impact.dependents, impact.dependents_truncated)
        self.print_assets("Depends on", impact, impact.dependencies, impact.dependencies_truncated)
        self.stdout.write(self.style.MIGRATE_HEADING(f"\nContacts to notify ({len(impact.contacts)})"))
        for contact in impact.contacts:
            self.stdout.write(f"  {contact.asset.name}: {contact.reason}")

    def print_connection(self, connection: Connection) -> None:
        if connection.kind == LinkKind.NONE:
            self.stdout.write("No link between these objects.")
            return
        if connection.kind == LinkKind.DEPENDS:
            self.stdout.write(f"{connection.end.name} depends on {connection.start.name} ({len(connection.paths)} path(s)):")
        else:
            self.stdout.write(f"Neither object depends on the other; they are linked by {len(connection.paths)} path(s):")
        for index, path in enumerate(connection.paths, start=1):
            self.stdout.write(f"\n  path {index}, {len(path)} hops: {connection.start.name}")
            for step in path:
                label = f" ({step.label})" if step.label else ""
                self.stdout.write(f"    -> {step.relation}{label}: {step.asset.name}")

    def print_relations(self, obj: models.Model) -> None:
        relations = discover_relations(obj)
        self.stdout.write(self.style.MIGRATE_HEADING(f"Relations of {obj._meta.verbose_name} {obj}"))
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
