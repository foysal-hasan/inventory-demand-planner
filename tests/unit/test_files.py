import pytest

from foundation.domain.errors import InvalidInput
from foundation.domain.files import decode_text, read_table


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_text_from_common_programs_can_be_read(encoding: str) -> None:
    columns, rows = read_table("Name,Note\nকামাল,ok\n".encode(encoding))
    assert columns == {"name", "note"} and list(rows) == [{"name": "কামাল", "note": "ok"}]


@pytest.mark.parametrize("data", [b"caf\xe9", b"\xff\xfe\x00", b"PK\x03\x04\xff"])
def test_other_files_get_advice(data: bytes) -> None:
    with pytest.raises(InvalidInput, match="Save it as UTF-8"):
        decode_text(data)
