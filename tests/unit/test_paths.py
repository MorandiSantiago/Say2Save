from __future__ import annotations

from pathlib import Path

from local_meeting_ai import paths
from local_meeting_ai.config import AppSettings
from local_meeting_ai.paths import AppPaths, default_models_directory


def test_default_models_are_outside_platform_user_data(tmp_path: Path) -> None:
    paths = AppPaths.from_settings(AppSettings(data_dir=tmp_path / "user-data"))
    assert paths.models == default_models_directory()
    assert not paths.models.is_relative_to(paths.root)


def test_explicit_models_directory_has_priority(tmp_path: Path) -> None:
    selected = tmp_path / "large-drive" / "models"
    paths = AppPaths.from_settings(
        AppSettings(data_dir=tmp_path / "user-data", models_dir=selected)
    )
    assert paths.models == selected.resolve()


def test_installed_package_inside_checkout_uses_its_own_environment(tmp_path, monkeypatch):
    project = tmp_path / "repo"
    source = project / "src" / "local_meeting_ai"
    source.mkdir(parents=True)
    (project / "pyproject.toml").touch()
    installation = project / "dist" / "pilot"
    prefix = installation / ".venv"
    package = prefix / "Lib" / "site-packages" / "local_meeting_ai"
    package.mkdir(parents=True)

    monkeypatch.setattr(paths.sys, "prefix", str(prefix))
    monkeypatch.setattr(paths, "__file__", str(package / "paths.py"))
    assert paths.installation_directory() == installation

    monkeypatch.setattr(paths, "__file__", str(source / "paths.py"))
    assert paths.installation_directory() == project
