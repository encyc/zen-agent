from pathlib import Path

import zenagent


def test_py_typed_marker_present():
    marker = Path(zenagent.__file__).parent / "py.typed"
    assert marker.is_file()
