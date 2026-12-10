"""Reading and changing the semantic model: every change checked against the catalog first and
written to the audit log; metrics certified only by their entity's Domain Head (P2.7).

**Certification.** A metric is certified only through ``certify``, by a Domain Head of the
entity's domain, and only while the entity validates. A save keeps a certification as long as
what it certified still holds: the metric's definition (aggregation, column, filters) and its
entity's source, table and domain. Change any of those and the certification lapses (the audit
entry names the lapsed metrics); the owning Domain Head certifies again. A save never grants
certification.

**Audit.** Each change is one entry: who, when, the state before and after, and the note.
Certification is checked against the log too: a metric marked certified in the files without
a matching certification on record is an error in ``issues()``, so hand edits can't certify.
"""

from collections.abc import Collection, Sequence
from uuid import uuid4

from pydantic import JsonValue

from harness.core import (
    AccessDeniedError,
    AuditEntry,
    AuditLog,
    CatalogStore,
    Clock,
    ConflictError,
    Entity,
    JoinStep,
    Metric,
    NotFoundError,
    SemanticModel,
    SemanticStore,
    Vocabulary,
)
from harness.semantic.validate import Issue, errors, validate

ENTITY_PUT = "semantic.entity.put"
ENTITY_DELETE = "semantic.entity.delete"
VOCABULARY_PUT = "semantic.vocabulary.put"
METRIC_CERTIFY = "semantic.metric.certify"
METRIC_DECERTIFY = "semantic.metric.decertify"
METRIC_ACTIONS = "semantic.metric."


class SemanticValidationError(ConflictError):
    """The change would leave the model with errors; nothing was saved."""

    def __init__(self, issues: list[Issue]) -> None:
        self.issues = issues
        first = issues[0].message if issues else "invalid"
        more = f" (and {len(issues) - 1} more)" if len(issues) > 1 else ""
        super().__init__(f"the semantic model would be invalid: {first}{more}")


class EntityNotFoundError(NotFoundError):
    pass


class CertificationDeniedError(AccessDeniedError):
    """Only a Domain Head of the entity's domain certifies its metrics."""


def definition(metric: Metric) -> dict[str, JsonValue]:
    """What a certification vouches for: how the metric is computed."""
    return metric.model_dump(mode="json", include={"aggregation", "column", "filters"})


def _anchor(entity: Entity) -> tuple[str, str, str]:
    return entity.source, entity.table, entity.domain


def _dump(entity: Entity | None) -> JsonValue:
    return entity.model_dump(mode="json") if entity is not None else None


class SemanticService:
    def __init__(
        self, store: SemanticStore, catalog: CatalogStore, audit: AuditLog, clock: Clock
    ) -> None:
        self._store = store
        self._catalog = catalog
        self._audit = audit
        self._clock = clock

    # ---------------------------------------------------------------- reading

    async def model(self) -> SemanticModel:
        return await self._store.load()

    async def entity(self, name: str) -> Entity:
        found = (await self._store.load()).entity(name)
        if found is None:
            raise EntityNotFoundError(f"no entity {name!r}")
        return found

    async def issues(self) -> list[Issue]:
        """The whole model checked against the catalog, and every certification against the
        audit log."""
        model = await self._store.load()
        issues = await validate(model, self._catalog)
        certified = [(e, m) for e in model.entities for m in e.metrics if m.certified]
        on_record = await self._on_record_all(certified)
        for entity in model.entities:
            for metric in entity.metrics:
                if metric.certified and (entity.name, metric.name) not in on_record:
                    issues.append(
                        Issue(
                            severity="error",
                            code="certification_not_on_record",
                            entity=entity.name,
                            member=metric.name,
                            message=(
                                f"metric {metric.name} is marked certified, but no certification "
                                f"by a {entity.domain} Domain Head covers its current definition"
                            ),
                        )
                    )
        return sorted(
            issues, key=lambda i: (i.severity != "error", i.entity or "", i.member or "", i.code)
        )

    async def _on_record_all(
        self, metrics: Collection[tuple[Entity, Metric]]
    ) -> set[tuple[str, str]]:
        """Which of ``metrics`` a certification on record covers: the latest certify or
        decertify entry for each is a certification of its current definition and domain. One
        audit read for all of them."""
        latest = await self._audit.latest(
            [f"{e.name}.{m.name}" for e, m in metrics], action_prefix=METRIC_ACTIONS
        )
        covered = set()
        for entity, metric in metrics:
            entry = latest.get(f"{entity.name}.{metric.name}")
            if (
                entry is not None
                and entry.action == METRIC_CERTIFY
                and entry.details.get("definition") == definition(metric)
                and entry.details.get("domain") == entity.domain
            ):
                covered.add((entity.name, metric.name))
        return covered

    async def audit_trail(self, subject: str | None = None, limit: int = 100) -> list[AuditEntry]:
        return list(
            await self._audit.entries(subject=subject, action_prefix="semantic.", limit=limit)
        )

    async def join_path(self, start: str, end: str) -> list[JoinStep]:
        model = await self._store.load()
        for name in (start, end):
            if model.entity(name) is None:
                raise EntityNotFoundError(f"no entity {name!r}")
        path = model.join_path(start, end)
        if path is None:
            raise EntityNotFoundError(f"no chain of joins connects {start} and {end}")
        return path

    # ---------------------------------------------------------------- changing

    async def _record(
        self, actor: str, action: str, subject: str, details: dict[str, JsonValue], note: str
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=f"audit-{uuid4().hex}",
                at=self._clock.now(),
                actor=actor,
                action=action,
                subject=subject,
                details=details,
                note=note.strip(),
            )
        )

    async def _checked(self, before: SemanticModel, after: SemanticModel) -> list[Issue]:
        """Refuse a change that adds errors; errors the model already had (in other
        entities, say) don't block it, so one broken entity can't freeze the rest."""
        issues = await validate(after, self._catalog)
        existing = set(errors(await validate(before, self._catalog)))
        if added := [issue for issue in errors(issues) if issue not in existing]:
            raise SemanticValidationError(added)
        return [issue for issue in issues if issue.severity == "warning"]

    async def check_entity(self, entity: Entity) -> list[Issue]:
        """The errors saving ``entity`` would add (none: it would save). Saves nothing."""
        model = await self._store.load()
        others = tuple(e for e in model.entities if e.name != entity.name)
        candidate = model.model_copy(
            update={"entities": tuple(sorted((*others, entity), key=lambda e: e.name))}
        )
        try:
            await self._checked(model, candidate)
        except SemanticValidationError as exc:
            return list(exc.issues)
        return []

    async def put_entity(self, entity: Entity, *, actor: str, note: str = "") -> list[Issue]:
        """Validate the model with this entity in it, then save and audit. Returns the
        warnings left. Certifications are kept while what they vouch for holds, and never
        granted here."""
        model = await self._store.load()
        current = model.entity(entity.name)
        metrics = []
        lapsed: list[JsonValue] = []
        granted = []
        for metric in entity.metrics:
            old = current.metric(metric.name) if current else None
            was = old is not None and old.certified
            holds = (
                was
                and current is not None
                and old is not None
                and definition(old) == definition(metric)
                and _anchor(current) == _anchor(entity)
            )
            if metric.certified and not was:
                granted.append(metric.name)
            if was and not holds:
                lapsed.append(metric.name)
            metrics.append(metric.model_copy(update={"certified": holds}))
        if granted:
            raise SemanticValidationError(
                [
                    Issue(
                        severity="error",
                        code="certification",
                        entity=entity.name,
                        member=name,
                        message=f"metric {name} can't be certified by saving it; a "
                        f"{entity.domain} Domain Head certifies it",
                    )
                    for name in granted
                ]
            )
        saved = entity.model_copy(update={"metrics": tuple(metrics)})
        others = tuple(e for e in model.entities if e.name != entity.name)
        candidate = model.model_copy(
            update={"entities": tuple(sorted((*others, saved), key=lambda e: e.name))}
        )
        issues = await self._checked(model, candidate)
        await self._store.put_entity(saved)
        await self._record(
            actor,
            ENTITY_PUT,
            entity.name,
            {"before": _dump(current), "after": _dump(saved), "lapsed": lapsed},
            note,
        )
        return issues

    async def delete_entity(self, name: str, *, actor: str, note: str = "") -> None:
        model = await self._store.load()
        current = model.entity(name)
        if current is None:
            raise EntityNotFoundError(f"no entity {name!r}")
        candidate = model.model_copy(
            update={"entities": tuple(e for e in model.entities if e.name != name)}
        )
        await self._checked(model, candidate)  # joins or terms that still need it block it
        await self._store.delete_entity(name)
        await self._record(actor, ENTITY_DELETE, name, {"before": _dump(current)}, note)

    async def put_vocabulary(
        self, vocabulary: Vocabulary, *, actor: str, note: str = ""
    ) -> list[Issue]:
        model = await self._store.load()
        issues = await self._checked(model, model.model_copy(update={"vocabulary": vocabulary}))
        await self._store.put_vocabulary(vocabulary)
        await self._record(
            actor,
            VOCABULARY_PUT,
            "vocabulary",
            {
                "before": model.vocabulary.model_dump(mode="json"),
                "after": vocabulary.model_dump(mode="json"),
            },
            note,
        )
        return issues

    async def certify(
        self,
        entity_name: str,
        metric_name: str,
        *,
        certified: bool,
        actor: str,
        domains: Collection[str],
        note: str = "",
    ) -> Metric:
        """Certify (or withdraw certification of) a metric. ``domains`` are the domains the
        caller heads: only a Domain Head of the entity's domain may do this."""
        (changed,) = await self.certify_many(
            [(entity_name, metric_name)],
            certified=certified,
            actor=actor,
            domains=domains,
            note=note,
        )
        return changed

    async def certify_many(
        self,
        metrics: Sequence[tuple[str, str]],
        *,
        certified: bool,
        actor: str,
        domains: Collection[str],
        note: str = "",
    ) -> list[Metric]:
        """Certify (or withdraw) several metrics, ``(entity, metric)`` pairs, possibly of
        different entities, in one go: all of them or none. Each must exist, belong to a
        domain the caller heads and, to be certified, sit in an entity that validates. Each
        changed entity is written once; each changed metric gets its own audit entry. Returns
        the metrics as they now are, in the order asked (repeats once)."""
        wanted = list(dict.fromkeys(metrics))
        model = await self._store.load()
        found: list[tuple[Entity, Metric]] = []
        for entity_name, metric_name in wanted:
            entity = model.entity(entity_name)
            if entity is None:
                raise EntityNotFoundError(f"no entity {entity_name!r}")
            metric = entity.metric(metric_name)
            if metric is None:
                raise EntityNotFoundError(f"entity {entity_name} has no metric {metric_name!r}")
            found.append((entity, metric))
        if denied := [(e, m) for e, m in found if e.domain not in domains]:
            entity, metric = denied[0]
            more = f" ({len(denied) - 1} more outside your domains)" if len(denied) > 1 else ""
            raise CertificationDeniedError(
                f"{entity.name}.{metric.name} belongs to the {entity.domain} domain; only its "
                f"Domain Head certifies it{more}"
            )
        if certified:
            names = {e.name for e, _ in found}
            broken = [i for i in errors(await validate(model, self._catalog)) if i.entity in names]
            if broken:
                raise SemanticValidationError(broken)
        on_record = await self._on_record_all(found) if certified else set()
        to_change = [
            (e, m)
            for e, m in found
            if m.certified != certified or (certified and (e.name, m.name) not in on_record)
        ]
        changed_names: dict[str, tuple[Entity, set[str]]] = {}
        for entity, metric in to_change:
            changed_names.setdefault(entity.name, (entity, set()))[1].add(metric.name)
        for entity, names in changed_names.values():
            await self._store.put_entity(
                entity.model_copy(
                    update={
                        "metrics": tuple(
                            m.model_copy(update={"certified": certified}) if m.name in names else m
                            for m in entity.metrics
                        )
                    }
                )
            )
        for entity, metric in to_change:
            await self._record(
                actor,
                METRIC_CERTIFY if certified else METRIC_DECERTIFY,
                f"{entity.name}.{metric.name}",
                {"definition": definition(metric), "domain": entity.domain},
                note,
            )
        return [
            m if m.certified == certified else m.model_copy(update={"certified": certified})
            for _, m in found
        ]
