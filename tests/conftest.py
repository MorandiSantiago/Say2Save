from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from local_meeting_ai.api.app import create_app
from local_meeting_ai.application import local_policy
from local_meeting_ai.config import AppSettings


@pytest.fixture
def allow_simulated_integrations(monkeypatch: pytest.MonkeyPatch):
    """Exercise preserved upstream features with test doubles behind the Say2Save policy."""
    def allow(*names: str) -> None:
        monkeypatch.setattr(
            local_policy,
            "RESTRICTED_INTEGRATIONS",
            local_policy.RESTRICTED_INTEGRATIONS.difference(names),
        )

    return allow


@pytest.fixture
def simulated_generation(allow_simulated_integrations) -> None:
    allow_simulated_integrations("generative AI")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "localmeet-data"


@pytest.fixture
def settings(data_dir: Path) -> AppSettings:
    return AppSettings(
        data_dir=data_dir,
        models_dir=data_dir / "models",
        testing=True,
        open_browser=False,
        max_upload_mb=2,
        log_level="WARNING",
    )


@pytest.fixture
def client(settings: AppSettings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client
