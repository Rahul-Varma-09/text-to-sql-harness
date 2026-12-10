"""Joins as Cube walks them: in their declared direction, from the many side to the one side.
Shared by ``validate_ir`` (can these members be asked together?) and retrieval (which joins to
show the IR generator)."""

from collections import deque
from collections.abc import Collection

from harness.core import CoreModel, JoinStep, SemanticModel


def reach(model: SemanticModel, start: str) -> set[str]:
    """Entities ``start`` reaches by following joins in their declared direction."""
    seen = {start}
    frontier = [start]
    while frontier:
        entity = model.entity(frontier.pop())
        for join in entity.joins if entity else ():
            if join.to not in seen:
                seen.add(join.to)
                frontier.append(join.to)
    return seen


def bridge(model: SemanticModel, names: Collection[str]) -> str | None:
    """For entities none of which reaches all the others: the model's entity that does (fewest
    entities reached, then name), which a query over them is asked from; None when one of
    them already does or no entity does."""
    wanted = set(names)
    if len(wanted) < 2 or any(wanted <= reach(model, e) for e in wanted):
        return None
    found = [e.name for e in model.entities if wanted <= reach(model, e.name)]
    return min(found, key=lambda e: (len(reach(model, e)), e)) if found else None


def bridge_paths(
    model: SemanticModel, start: str, names: Collection[str]
) -> tuple[tuple[str, ...], ...]:
    """The entities on each directed path from ``start`` to each of ``names``, e.g.
    ``(("shipments", "orders"), ("shipments", "fulfilment_centres"))``: Cube's join hints."""
    paths = []
    for end in sorted(set(names) - {start}):
        steps = directed_path(model, start, end) or []
        paths.append((start, *(s.join.to for s in steps)))
    return tuple(paths)


def directed_path(model: SemanticModel, start: str, end: str) -> list[JoinStep] | None:
    """The shortest chain of joins from ``start`` to ``end`` walking each join only in its
    declared direction; None when ``end`` can't be reached. Ties go to declaration order."""
    if model.entity(start) is None or model.entity(end) is None:
        return None
    previous: dict[str, JoinStep | None] = {start: None}
    queue = deque([start])
    while queue:
        name = queue.popleft()
        if name == end:
            path: list[JoinStep] = []
            while (step := previous[name]) is not None:
                path.append(step)
                name = step.entity
            return path[::-1]
        entity = model.entity(name)
        for join in entity.joins if entity else ():
            if join.to not in previous and model.entity(join.to) is not None:
                previous[join.to] = JoinStep(entity=name, join=join)
                queue.append(join.to)
    return None


class JoinPlan(CoreModel):
    """How a set of entities combines in one query."""

    roots: tuple[str, ...]
    """Entities that reach every other one: a question can be asked from any of them."""
    steps: tuple[JoinStep, ...]
    """Every join on a directed path between two of the entities, once, in a stable order;
    may pass through entities outside the set (bridges)."""


def join_plan(model: SemanticModel, entities: Collection[str]) -> JoinPlan:
    names = sorted({e for e in entities if model.entity(e) is not None})
    roots = tuple(n for n in names if set(names) <= reach(model, n))
    steps: dict[tuple[str, str], JoinStep] = {}
    for start in names:
        for end in names:
            if start == end:
                continue
            for step in directed_path(model, start, end) or ():
                steps.setdefault((step.entity, step.join.to), step)
    return JoinPlan(roots=roots, steps=tuple(steps[k] for k in sorted(steps)))
