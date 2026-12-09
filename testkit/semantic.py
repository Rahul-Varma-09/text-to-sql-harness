"""The repository's starter semantic model, with certification set by the test.

Domain heads certify metrics in the app, and the committed ``semantic/model`` carries those
certifications. A test about certification (caveats for uncertified metrics, the certify flow,
the cards' certified flag) must not depend on which metrics happen to be certified there, so it
loads the starter through here and names the metrics it wants certified: every other metric is
uncertified.
"""

from collections.abc import Iterable
from pathlib import Path

from harness.core import SemanticModel
from harness.semantic import YamlSemanticStore

REPO = Path(__file__).resolve().parents[1]
STARTER_DIR = REPO / "semantic" / "model"


def with_certified(model: SemanticModel, refs: Iterable[str] = ()) -> SemanticModel:
    """``model`` with exactly the metrics in ``refs`` (``entity.metric``) certified."""
    wanted = frozenset(refs)
    entities = tuple(
        e.model_copy(
            update={
                "metrics": tuple(
                    m.model_copy(update={"certified": f"{e.name}.{m.name}" in wanted})
                    for m in e.metrics
                )
            }
        )
        for e in model.entities
    )
    return model.model_copy(update={"entities": entities})


async def load_starter(*, certified: Iterable[str] = ()) -> SemanticModel:
    """The starter model with only ``certified`` certified (none by default)."""
    return with_certified(await YamlSemanticStore(STARTER_DIR).load(), certified)


async def copy_starter(directory: Path, *, certified: Iterable[str] = ()) -> Path:
    """Write the starter model to ``directory`` as YAML, with only ``certified`` certified."""
    store = YamlSemanticStore(directory)
    model = await load_starter(certified=certified)
    for entity in model.entities:
        await store.put_entity(entity)
    await store.put_vocabulary(model.vocabulary)
    return directory
