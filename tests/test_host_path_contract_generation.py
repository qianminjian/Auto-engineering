"""Worker artifact paths require an unambiguous positive generation."""

from __future__ import annotations

import pytest

from auto_engineering.host.path_contract import (
    worker_native_result_path,
    worker_outcome_path,
)


@pytest.mark.parametrize(
    "path_builder",
    [worker_outcome_path, worker_native_result_path],
)
@pytest.mark.parametrize("generation", [True, 1.5, "1", 0, -1])
def test_worker_path_rejects_invalid_generation(path_builder, generation) -> None:
    with pytest.raises(ValueError, match=r"WORKER_.*_PATH_INPUT_INVALID"):
        path_builder("action-1", "developer-0", generation)
