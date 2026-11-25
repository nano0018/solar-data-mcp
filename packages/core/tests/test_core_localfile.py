"""F5: local sync `source` must be an existing regular tabular file — not a
directory, special file, or a non-data file laundered through a .csv symlink."""

from pathlib import Path

import pytest
from solar_mcp_core.errors import BadInput
from solar_mcp_core.localfile import resolve_local_data_file


def test_accepts_regular_csv(tmp_path: Path) -> None:
    p = tmp_path / "data.csv"
    p.write_text("a,b\n1,2\n")
    assert resolve_local_data_file(str(p)) == p.resolve()


def test_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(BadInput, match="source"):
        resolve_local_data_file(str(tmp_path / "nope.csv"))


def test_rejects_non_data_extension(tmp_path: Path) -> None:
    # e.g. pointing at a credentials file with no tabular extension
    p = tmp_path / "id_rsa"
    p.write_text("-----BEGIN KEY-----")
    with pytest.raises(BadInput, match="tabular data file"):
        resolve_local_data_file(str(p))


def test_rejects_directory(tmp_path: Path) -> None:
    with pytest.raises(BadInput):
        resolve_local_data_file(str(tmp_path))


def test_symlink_to_non_data_file_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "passwd"
    target.write_text("root:x:0:0:")
    link = tmp_path / "innocent.csv"
    link.symlink_to(target)
    # Resolves to `passwd` (no data extension) — a .csv symlink cannot launder it.
    with pytest.raises(BadInput, match="tabular data file"):
        resolve_local_data_file(str(link))


def test_resolve_local_file_guards(tmp_path: Path) -> None:
    from solar_mcp_core.localfile import resolve_local_file

    good = tmp_path / "a.pdf"
    good.write_bytes(b"%PDF-1.7 body")
    assert resolve_local_file(str(good), suffixes=(".pdf",), magic=b"%PDF-") == good.resolve()
    with pytest.raises(BadInput, match="existing file"):
        resolve_local_file(str(tmp_path / "x.pdf"), suffixes=(".pdf",))
    with pytest.raises(BadInput, match="regular file"):
        resolve_local_file(str(tmp_path), suffixes=(".pdf",))
    wrong_ext = tmp_path / "a.txt"
    wrong_ext.write_bytes(b"%PDF-1.7 body")
    with pytest.raises(BadInput, match="ending in"):
        resolve_local_file(str(wrong_ext), suffixes=(".pdf",))
    fake = tmp_path / "b.pdf"
    fake.write_bytes(b"not a pdf at all")
    with pytest.raises(BadInput, match="wrong format"):
        resolve_local_file(str(fake), suffixes=(".pdf",), magic=b"%PDF-")
    with pytest.raises(BadInput, match="bytes"):
        resolve_local_file(str(good), suffixes=(".pdf",), max_bytes=3)
