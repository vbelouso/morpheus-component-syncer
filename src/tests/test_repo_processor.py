from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def reset_rpm_singleton():
    from exploit_iq_commons.utils.source_rpm_downloader import RPMDependencyManager
    RPMDependencyManager._instance = None
    yield
    RPMDependencyManager._instance = None


def make_source_info(include: list[str]):
    source_info = MagicMock()
    source_info.include = [Path(p) for p in include]
    return source_info


@patch("repo_processor.DocumentEmbedding")
def test_c_project_sets_rpm_cache_dir(mock_embedding_cls, tmp_path):
    from exploit_iq_commons.utils.source_rpm_downloader import RPMDependencyManager
    from repo_processor import collect_and_serialize_documents

    mock_embedder = MagicMock()
    mock_embedder.collect_documents.return_value = [MagicMock()]
    mock_embedder.get_repo_path.return_value = tmp_path
    mock_embedding_cls.return_value = mock_embedder

    source_info = make_source_info(["src/main.c", "include/lib.h"])

    with patch("builtins.open", MagicMock()), patch("pickle.dump"):
        collect_and_serialize_documents(source_info, tmp_path)

    rpm_manager = RPMDependencyManager.get_instance()
    actual = rpm_manager.get_rpm_cache_dir()
    print(f"\n  RPM cache dir: '{actual}'")
    assert actual == ".cache/am_cache/rpms", (
        f"Expected '.cache/am_cache/rpms', got '{actual}'"
    )


EXPECTED_DEFAULT_RPM_CACHE_DIR = "/morpheus-data/rpms/"


@patch("repo_processor.DocumentEmbedding")
def test_non_c_project_does_not_set_rpm_cache_dir(mock_embedding_cls, tmp_path):
    from exploit_iq_commons.utils.source_rpm_downloader import RPMDependencyManager
    from repo_processor import collect_and_serialize_documents

    mock_embedder = MagicMock()
    mock_embedder.collect_documents.return_value = [MagicMock()]
    mock_embedder.get_repo_path.return_value = tmp_path
    mock_embedding_cls.return_value = mock_embedder

    source_info = make_source_info(["src/main.py", "requirements.txt"])

    with patch("builtins.open", MagicMock()), patch("pickle.dump"):
        collect_and_serialize_documents(source_info, tmp_path)

    rpm_manager = RPMDependencyManager.get_instance()
    actual = rpm_manager.get_rpm_cache_dir()
    print(f"\n  RPM cache dir: '{actual}'")
    assert actual == EXPECTED_DEFAULT_RPM_CACHE_DIR, (
        f"Expected '{EXPECTED_DEFAULT_RPM_CACHE_DIR}', got '{actual}'"
    )
