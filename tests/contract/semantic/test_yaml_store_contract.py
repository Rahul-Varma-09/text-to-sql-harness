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
