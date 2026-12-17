import types

import pytest

from apps.importer import ecom_dump
from tests.importer.fixtures import build_dump, write_dump


def test_eager_reader_yields_lazily_from_the_parsed_list(tmp_path):
    path = write_dump(tmp_path / "d.json")
    it = ecom_dump.iter_objects(path)
    assert isinstance(it, types.GeneratorType)
    first = next(it)
    assert first["model"] == "products.brand"
    assert len(list(it)) == len(build_dump()) - 1


def test_lazy_reader_matches_eager_and_is_chunked(tmp_path, monkeypatch):
    path = write_dump(tmp_path / "d.json")
    monkeypatch.setattr(ecom_dump, "CHUNK_CHARS", 64)  # objects straddle many chunk boundaries
    lazy = ecom_dump.iter_objects(path, lazy_threshold=0)
    assert isinstance(lazy, types.GeneratorType)
    assert next(lazy) == build_dump()[0]  # yields before the rest of the file is read
    assert [build_dump()[0]] + list(lazy) == list(ecom_dump.iter_objects(path))


def test_threshold_selects_the_reader(tmp_path):
    path = write_dump(tmp_path / "d.json")
    size = path.stat().st_size
    assert ecom_dump.iter_objects(path, lazy_threshold=size + 1).gi_code.co_name == "_iter_eager"
    assert ecom_dump.iter_objects(path, lazy_threshold=size).gi_code.co_name == "_iter_lazy"


@pytest.mark.parametrize("threshold", [None, 0])
@pytest.mark.parametrize(
    "text", ["{not json", '[{"model": "a.b", "fields": {}}', "{}", "[1, 2]", "", '["x"]']
)
def test_malformed_input_raises_dump_error(tmp_path, text, threshold):
    path = tmp_path / "bad.json"
    path.write_text(text)
    with pytest.raises(ecom_dump.DumpError):
        list(ecom_dump.iter_objects(path, lazy_threshold=threshold))


def test_missing_file_is_a_dump_error(tmp_path):
    with pytest.raises(ecom_dump.DumpError):
        ecom_dump.iter_objects(tmp_path / "nope.json")
