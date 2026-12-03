"""CatalogStore on Postgres (tables from migrations 0002_catalog and 0004_object_details)."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection, errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.core import (
    Artifact,
    ArtifactDraft,
    ArtifactRevision,
    ArtifactStatus,
    CatalogObject,
    CatalogSource,
    ColumnInfo,
    ColumnProfile,
    ConflictError,
    EvidenceItem,
    ForeignKey,
    IngestRun,
    NotFoundError,
    ObjectRef,
    RunStatus,
    SourceObject,
    StoredProfile,
    artifact_content_hash,
)

Row = dict[str, Any]

OBJECT_COLUMNS = (
    "object_id, source_id, namespace, name, kind, comment, primary_key, sort_key, "
    "partition_key, estimated_rows, engine, foreign_keys, object_hash, first_seen_run, "
    "last_seen_run, removed_in_run"
)
ARTIFACT_COLUMNS = (
    "artifact_id, source_id, kind, subject, payload, status, confidence, impact, version, "
    "content_hash, created_at, updated_at, updated_by"
)
RUN_COLUMNS = "run_id, source_id, started_at, finished_at, status, schema_hash, stats, error"


def _run(row: Row) -> IngestRun:
    return IngestRun.model_validate(row)


def _object(row: Row, columns: Sequence[Row]) -> CatalogObject:
    return CatalogObject(
        object_id=row["object_id"],
        source_id=row["source_id"],
        object=SourceObject(
            ref=ObjectRef(namespace=row["namespace"], name=row["name"]),
            kind=row["kind"],
            columns=tuple(
                ColumnInfo(
                    name=c["name"],
                    native_type=c["native_type"],
                    nullable=c["nullable"],
                    comment=c["comment"],
                )
                for c in columns
            ),
            primary_key=tuple(row["primary_key"]),
            sort_key=tuple(row["sort_key"]),
            partition_key=tuple(row["partition_key"]),
            estimated_rows=row["estimated_rows"],
            comment=row["comment"],
            engine=row["engine"],
            foreign_keys=tuple(ForeignKey.model_validate(k) for k in row["foreign_keys"]),
        ),
        object_hash=row["object_hash"],
        first_seen_run=row["first_seen_run"],
        last_seen_run=row["last_seen_run"],
        removed_in_run=row["removed_in_run"],
    )


def _artifact(row: Row) -> Artifact:
    return Artifact.model_validate(row)


class PostgresCatalogStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    # ---------------------------------------------------------------- sources and runs

    async def upsert_source(self, source: CatalogSource) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO catalog_sources (source_id, engine, display_name, description, "
                "created_at, updated_at) VALUES (%(source_id)s, %(engine)s, %(display_name)s, "
                "%(description)s, %(created_at)s, %(updated_at)s) ON CONFLICT (source_id) DO "
                "UPDATE SET engine = EXCLUDED.engine, display_name = EXCLUDED.display_name, "
                "description = EXCLUDED.description, updated_at = EXCLUDED.updated_at",
                source.model_dump(),
            )

    async def get_source(self, source_id: str) -> CatalogSource | None:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT * FROM catalog_sources WHERE source_id = %s", (source_id,)
            )
            row = await cur.fetchone()
        return CatalogSource.model_validate(row) if row else None

    async def list_sources(self) -> Sequence[CatalogSource]:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT * FROM catalog_sources ORDER BY source_id"
            )
            return tuple(CatalogSource.model_validate(r) for r in await cur.fetchall())

    @staticmethod
    def _run_params(run: IngestRun) -> dict[str, Any]:
        return run.model_dump() | {"status": run.status.value, "stats": Jsonb(run.stats)}

    async def add_run(self, run: IngestRun) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    f"INSERT INTO ingest_runs ({RUN_COLUMNS}) VALUES (%(run_id)s, %(source_id)s, "  # noqa: S608
                    "%(started_at)s, %(finished_at)s, %(status)s, %(schema_hash)s, %(stats)s, "
                    "%(error)s)",
                    self._run_params(run),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError(f"run {run.run_id!r} exists") from exc
        except errors.ForeignKeyViolation as exc:
            raise NotFoundError(f"no source {run.source_id!r}") from exc

    async def update_run(self, run: IngestRun) -> None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE ingest_runs SET source_id = %(source_id)s, started_at = %(started_at)s, "
                "finished_at = %(finished_at)s, status = %(status)s, "
                "schema_hash = %(schema_hash)s, stats = %(stats)s, error = %(error)s "
                "WHERE run_id = %(run_id)s",
                self._run_params(run),
            )
        if cur.rowcount == 0:
            raise NotFoundError(f"no run {run.run_id!r}")

    async def get_run(self, run_id: str) -> IngestRun | None:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                f"SELECT {RUN_COLUMNS} FROM ingest_runs WHERE run_id = %s",  # noqa: S608
                (run_id,),
            )
            row = await cur.fetchone()
        return _run(row) if row else None

    async def latest_run(self, source_id: str, status: RunStatus | None = None) -> IngestRun | None:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                f"SELECT {RUN_COLUMNS} FROM ingest_runs WHERE source_id = %s "  # noqa: S608
                "AND (%s::text IS NULL OR status = %s) "
                "ORDER BY started_at DESC, run_id DESC LIMIT 1",
                (source_id, status and status.value, status and status.value),
            )
            row = await cur.fetchone()
        return _run(row) if row else None

    # ---------------------------------------------------------------- objects and profiles

    @staticmethod
    async def _columns(
        conn: AsyncConnection[Any], object_ids: Sequence[str]
    ) -> dict[str, list[Row]]:
        cur = await conn.cursor(row_factory=dict_row).execute(
            "SELECT object_id, name, native_type, nullable, comment FROM catalog_columns "
            "WHERE object_id = ANY(%s) ORDER BY object_id, ordinal",
            (list(object_ids),),
        )
        grouped: dict[str, list[Row]] = defaultdict(list)
        for row in await cur.fetchall():
            grouped[row["object_id"]].append(row)
        return grouped

    async def put_object(self, obj: CatalogObject) -> CatalogObject:
        o = obj.object
        try:
            async with self._pool.connection() as conn, conn.transaction():
                cur = await conn.cursor(row_factory=dict_row).execute(
                    "SELECT object_id, first_seen_run FROM catalog_objects "
                    "WHERE source_id = %s AND namespace = %s AND name = %s FOR UPDATE",
                    (obj.source_id, o.ref.namespace, o.ref.name),
                )
                existing = await cur.fetchone()
                if existing is not None:
                    obj = obj.model_copy(
                        update={
                            "object_id": existing["object_id"],
                            "first_seen_run": existing["first_seen_run"],
                        }
                    )
                params = {
                    "object_id": obj.object_id,
                    "source_id": obj.source_id,
                    "namespace": o.ref.namespace,
                    "name": o.ref.name,
                    "kind": o.kind.value,
                    "comment": o.comment,
                    "primary_key": list(o.primary_key),
                    "sort_key": list(o.sort_key),
                    "partition_key": list(o.partition_key),
                    "estimated_rows": o.estimated_rows,
                    "engine": o.engine,
                    "foreign_keys": Jsonb([k.model_dump(mode="json") for k in o.foreign_keys]),
                    "object_hash": obj.object_hash,
                    "first_seen_run": obj.first_seen_run,
                    "last_seen_run": obj.last_seen_run,
                    "removed_in_run": obj.removed_in_run,
                }
                await conn.execute(
                    f"INSERT INTO catalog_objects ({OBJECT_COLUMNS}) VALUES (%(object_id)s, "  # noqa: S608
                    "%(source_id)s, %(namespace)s, %(name)s, %(kind)s, %(comment)s, "
                    "%(primary_key)s, %(sort_key)s, %(partition_key)s, %(estimated_rows)s, "
                    "%(engine)s, %(foreign_keys)s, "
                    "%(object_hash)s, %(first_seen_run)s, %(last_seen_run)s, %(removed_in_run)s) "
                    "ON CONFLICT (object_id) DO UPDATE SET kind = EXCLUDED.kind, "
                    "comment = EXCLUDED.comment, primary_key = EXCLUDED.primary_key, "
                    "sort_key = EXCLUDED.sort_key, partition_key = EXCLUDED.partition_key, "
                    "estimated_rows = EXCLUDED.estimated_rows, engine = EXCLUDED.engine, "
                    "foreign_keys = EXCLUDED.foreign_keys, object_hash = EXCLUDED.object_hash, "
                    "last_seen_run = EXCLUDED.last_seen_run, "
                    "removed_in_run = EXCLUDED.removed_in_run",
                    params,
                )
                await conn.execute(
                    "DELETE FROM catalog_columns WHERE object_id = %s", (obj.object_id,)
                )
                async with conn.cursor() as cur2:
                    await cur2.executemany(
                        "INSERT INTO catalog_columns (object_id, ordinal, name, native_type, "
                        "nullable, comment) VALUES (%s, %s, %s, %s, %s, %s)",
                        [
                            (obj.object_id, i, c.name, c.native_type, c.nullable, c.comment)
                            for i, c in enumerate(o.columns)
                        ],
                    )
        except errors.ForeignKeyViolation as exc:
            raise NotFoundError(
                f"unknown source or run for {o.ref.name!r}: {exc.diag.message_detail}"
            ) from exc
        return obj

    async def get_object(self, source_id: str, ref: ObjectRef) -> CatalogObject | None:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                f"SELECT {OBJECT_COLUMNS} FROM catalog_objects "  # noqa: S608
                "WHERE source_id = %s AND namespace = %s AND name = %s",
                (source_id, ref.namespace, ref.name),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            columns = await self._columns(conn, [row["object_id"]])
        return _object(row, columns[row["object_id"]])

    async def list_objects(
        self, source_id: str, *, include_removed: bool = False
    ) -> Sequence[CatalogObject]:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                f"SELECT {OBJECT_COLUMNS} FROM catalog_objects WHERE source_id = %s "  # noqa: S608
                "AND (%s OR removed_in_run IS NULL) ORDER BY namespace, name",
                (source_id, include_removed),
            )
            rows = await cur.fetchall()
            columns = await self._columns(conn, [r["object_id"] for r in rows])
        return tuple(_object(r, columns[r["object_id"]]) for r in rows)

    async def mark_removed(self, source_id: str, refs: Sequence[ObjectRef], run_id: str) -> int:
        if not refs:
            return 0
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE catalog_objects SET removed_in_run = %s WHERE source_id = %s "
                "AND removed_in_run IS NULL AND (namespace, name) IN "
                "(SELECT * FROM unnest(%s::text[], %s::text[]))",
                (run_id, source_id, [r.namespace for r in refs], [r.name for r in refs]),
            )
            return cur.rowcount

    async def put_profiles(
        self, object_id: str, run_id: str, profiles: Sequence[ColumnProfile], at: datetime
    ) -> None:
        async with self._pool.connection() as conn, conn.transaction():
            found = await (
                await conn.execute(
                    "SELECT 1 FROM catalog_objects WHERE object_id = %s", (object_id,)
                )
            ).fetchone()
            if found is None:
                raise NotFoundError(f"no object {object_id!r}")
            await conn.execute("DELETE FROM column_profiles WHERE object_id = %s", (object_id,))
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO column_profiles (object_id, column_name, run_id, profile, "
                    "profiled_at) VALUES (%s, %s, %s, %s, %s)",
                    [
                        (object_id, p.column, run_id, Jsonb(p.model_dump(mode="json")), at)
                        for p in profiles
                    ],
                )

    async def get_profiles(self, object_id: str) -> Sequence[StoredProfile]:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT object_id, run_id, profile, profiled_at FROM column_profiles "
                "WHERE object_id = %s ORDER BY column_name",
                (object_id,),
            )
            return tuple(StoredProfile.model_validate(r) for r in await cur.fetchall())

    # ---------------------------------------------------------------- artifacts

    async def save_artifact(
        self, draft: ArtifactDraft, evidence: Sequence[EvidenceItem], at: datetime
    ) -> Artifact:
        content_hash = artifact_content_hash(
            draft.payload, draft.status, draft.confidence, draft.impact, evidence
        )
        try:
            async with self._pool.connection() as conn, conn.transaction():
                cur = await conn.cursor(row_factory=dict_row).execute(
                    f"SELECT {ARTIFACT_COLUMNS} FROM artifacts "  # noqa: S608
                    "WHERE source_id = %s AND kind = %s AND subject = %s FOR UPDATE",
                    (draft.source_id, draft.kind, draft.subject),
                )
                row = await cur.fetchone()
                current = _artifact(row) if row else None
                if current is not None and current.content_hash == content_hash:
                    return current
                artifact = Artifact(
                    artifact_id=current.artifact_id if current else f"a-{uuid4().hex}",
                    source_id=draft.source_id,
                    kind=draft.kind,
                    subject=draft.subject,
                    payload=draft.payload,
                    status=draft.status,
                    confidence=draft.confidence,
                    impact=draft.impact,
                    version=current.version + 1 if current else 1,
                    content_hash=content_hash,
                    created_at=current.created_at if current else at,
                    updated_at=at,
                    updated_by=draft.updated_by,
                )
                await self._write_artifact(conn, artifact, draft.reason, evidence, at)
                return artifact
        except errors.ForeignKeyViolation as exc:
            raise NotFoundError(f"no source {draft.source_id!r}") from exc
        except errors.UniqueViolation as exc:  # a concurrent first save of the same subject
            raise ConflictError(f"artifact {draft.subject!r} was created concurrently") from exc

    @staticmethod
    async def _write_artifact(
        conn: AsyncConnection[Any],
        a: Artifact,
        reason: str,
        evidence: Sequence[EvidenceItem],
        at: datetime,
    ) -> None:
        params = a.model_dump() | {"status": a.status.value, "payload": Jsonb(a.payload)}
        await conn.execute(
            f"INSERT INTO artifacts ({ARTIFACT_COLUMNS}) VALUES (%(artifact_id)s, %(source_id)s, "  # noqa: S608
            "%(kind)s, %(subject)s, %(payload)s, %(status)s, %(confidence)s, %(impact)s, "
            "%(version)s, %(content_hash)s, %(created_at)s, %(updated_at)s, %(updated_by)s) "
            "ON CONFLICT (artifact_id) DO UPDATE SET payload = EXCLUDED.payload, "
            "status = EXCLUDED.status, confidence = EXCLUDED.confidence, "
            "impact = EXCLUDED.impact, version = EXCLUDED.version, "
            "content_hash = EXCLUDED.content_hash, updated_at = EXCLUDED.updated_at, "
            "updated_by = EXCLUDED.updated_by",
            params,
        )
        await conn.execute(
            "INSERT INTO artifact_revisions (artifact_id, version, payload, status, confidence, "
            "impact, content_hash, changed_at, changed_by, reason) VALUES (%s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s)",
            (
                a.artifact_id,
                a.version,
                Jsonb(a.payload),
                a.status.value,
                a.confidence,
                a.impact,
                a.content_hash,
                at,
                a.updated_by,
                reason,
            ),
        )
        async with conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO artifact_evidence (artifact_id, version, ordinal, kind, score, "
                "details, observed_at, run_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        a.artifact_id,
                        a.version,
                        i,
                        e.kind,
                        e.score,
                        Jsonb(e.details),
                        e.observed_at,
                        e.run_id,
                    )
                    for i, e in enumerate(evidence)
                ],
            )

    async def _artifacts(self, where: str, params: Sequence[Any]) -> list[Artifact]:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                f"SELECT {ARTIFACT_COLUMNS} FROM artifacts WHERE {where} ORDER BY kind, subject",  # noqa: S608
                params,
            )
            return [_artifact(r) for r in await cur.fetchall()]

    async def get_artifact(self, artifact_id: str) -> Artifact | None:
        found = await self._artifacts("artifact_id = %s", (artifact_id,))
        return found[0] if found else None

    async def find_artifact(self, source_id: str, kind: str, subject: str) -> Artifact | None:
        found = await self._artifacts(
            "source_id = %s AND kind = %s AND subject = %s", (source_id, kind, subject)
        )
        return found[0] if found else None

    async def list_artifacts(
        self,
        source_id: str,
        *,
        kind: str | None = None,
        status: ArtifactStatus | None = None,
    ) -> Sequence[Artifact]:
        status_value = status.value if status else None
        return tuple(
            await self._artifacts(
                "source_id = %s AND (%s::text IS NULL OR kind = %s) "
                "AND (%s::text IS NULL OR status = %s)",
                (source_id, kind, kind, status_value, status_value),
            )
        )

    async def latest_evidence(
        self, source_id: str, *, kind: str | None = None
    ) -> Mapping[str, Sequence[EvidenceItem]]:
        async with self._pool.connection() as conn:
            artifacts = await (
                await conn.execute(
                    "SELECT artifact_id FROM artifacts WHERE source_id = %s "
                    "AND (%s::text IS NULL OR kind = %s)",
                    (source_id, kind, kind),
                )
            ).fetchall()
            rows = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT e.artifact_id, e.kind, e.score, e.details, e.observed_at, e.run_id "
                    "FROM artifacts a JOIN artifact_evidence e "
                    "ON e.artifact_id = a.artifact_id AND e.version = a.version "
                    "WHERE a.source_id = %s AND (%s::text IS NULL OR a.kind = %s) "
                    "ORDER BY e.artifact_id, e.ordinal",
                    (source_id, kind, kind),
                )
            ).fetchall()
        found: dict[str, list[EvidenceItem]] = {artifact_id: [] for (artifact_id,) in artifacts}
        for row in rows:
            found[row.pop("artifact_id")].append(EvidenceItem.model_validate(row))
        return {artifact_id: tuple(items) for artifact_id, items in found.items()}

    async def artifact_history(self, artifact_id: str) -> Sequence[ArtifactRevision]:
        async with self._pool.connection() as conn:
            revisions = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT artifact_id, version, payload, status, confidence, impact, "
                    "content_hash, changed_at, changed_by, reason FROM artifact_revisions "
                    "WHERE artifact_id = %s ORDER BY version",
                    (artifact_id,),
                )
            ).fetchall()
            evidence_rows = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT version, kind, score, details, observed_at, run_id "
                    "FROM artifact_evidence WHERE artifact_id = %s ORDER BY version, ordinal",
                    (artifact_id,),
                )
            ).fetchall()
        evidence: Mapping[int, list[EvidenceItem]] = defaultdict(list)
        for row in evidence_rows:
            version = row.pop("version")
            evidence[version].append(EvidenceItem.model_validate(row))
        return tuple(
            ArtifactRevision.model_validate(r | {"evidence": tuple(evidence[r["version"]])})
            for r in revisions
        )
