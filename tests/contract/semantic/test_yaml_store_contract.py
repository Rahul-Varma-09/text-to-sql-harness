"""T2: the YAML file store passes the SemanticStore contract, and its files are what a person
would write by hand."""

from pathlib import Path

import pytest

from harness.core import SemanticStore
from harness.semantic import SemanticFileError, YamlSemanticStore
from testkit.contracts import SemanticStoreContract
from testkit.contracts.semantic import entity


class TestYamlSemanticStore(SemanticStoreContract):
    @pytest.fixture
    def store(self, tmp_path: Path) -> SemanticStore:
        return YamlSemanticStore(tmp_path / "model")


async def test_files_are_short_and_where_their_names_say(tmp_path: Path) -> None:
    store = YamlSemanticStore(tmp_path)
    await store.put_entity(entity("trips"))
    text = (tmp_path / "dw_ch" / "trips.yaml").read_text()
    assert text.startswith("name: trips\nsource: dw_ch\ntable: silver.sz_trips\n")
    assert "certified" not in text  # defaults are left out
    assert "description" not in text


async def test_misplaced_or_malformed_files_are_named(tmp_path: Path) -> None:
    store = YamlSemanticStore(tmp_path)
    await store.put_entity(entity("trips"))
    (tmp_path / "dw_ch" / "trips.yaml").rename(tmp_path / "dw_ch" / "rides.yaml")
    with pytest.raises(SemanticFileError, match=r"dw_ch/rides\.yaml: holds entity 'trips'"):
        await store.load()
    (tmp_path / "dw_ch" / "rides.yaml").write_text("name: [unclosed\n")
    with pytest.raises(SemanticFileError, match=r"rides\.yaml: not valid YAML"):
        await store.load()


async def test_reads_are_parsed_once_until_a_file_changes(tmp_path: Path) -> None:
    store = YamlSemanticStore(tmp_path)
    await store.put_entity(entity("trips"))
    first = await store.load()
    assert await store.load() is first  # nothing changed on disk: no parse

    path = tmp_path / "dw_ch" / "trips.yaml"
    path.write_text(path.read_text() + "description: Edited by hand.\n")  # outside the API
    edited = await store.load()
    assert edited is not first
    found = edited.entity("trips")
    assert found is not None
    assert found.description == "Edited by hand."

    await store.put_entity(entity("vehicles"))
    assert [e.name for e in (await store.load()).entities] == ["trips", "vehicles"]
    path.unlink()
    assert [e.name for e in (await store.load()).entities] == ["vehicles"]
