import logging
import pickle
import time
from collections import Counter
from pathlib import Path
from typing import List

import git
from agent_morpheus_common_lib.data_models.input import (
    GitSourceInfo,
)
from agent_morpheus_common_lib.embedding.document_embedding import DocumentEmbedding
from dotenv import load_dotenv
from minio.error import S3Error
from pydantic import BaseModel

from logger import setup_logging
from s3_storage_client import S3Config, S3StorageClient

load_dotenv()

setup_logging()
logger = logging.getLogger(__name__)


s3_config = S3Config()

s3_storage_client = S3StorageClient(
    endpoint=s3_config.endpoint,
    access_key=s3_config.access_key,
    secret_key=s3_config.secret_key,
    secure=s3_config.secure,
)


class DummyEmbedding:
    def __str__(self):
        return "DummyEmbedding"


GIT_DIRECTORY = Path("/tmp/git")
SHA_COMMIT_META_KEY = "x-amz-meta-commit-sha"
DEFAULT_BUCKET_NAME = "cloud-syncer"


json_str = """
{
  "report_id": "report-001",
  "source_info": [
    {
      "type": "git",
      "source_type": "code",
      "git_repo": "https://github.com/nv-morpheus/Morpheus.git",
      "ref": "v24.03.02",
      "include": [
        "**/*.cpp",
        "**/*.cu",
        "**/*.cuh",
        "**/*.h",
        "**/*.hpp",
        "**/*.ipynb",
        "**/*.py",
        "**/*Dockerfile"
      ],
      "exclude": [
        "tests/**/*"
      ]
    },
    {
      "type": "git",
      "source_type": "doc",
      "git_repo": "https://github.com/nv-morpheus/Morpheus.git",
      "ref": "v24.03.02",
      "include": [
        "**/*.md",
        "docs/**/*.rst"
      ],
      "exclude": []
    }
  ]
}
"""


class GitSourceInfoExtended(BaseModel):
    report_id: str
    source_info: List[GitSourceInfo]


def parse_payload(json_data: str) -> GitSourceInfoExtended:
    return GitSourceInfoExtended.model_validate_json(json_data)


def get_repo_s3_prefix(repo_url: str, ref: str) -> str:
    safe_repo = repo_url.replace("https://", "").replace("/", ".").replace(":", "")
    return f"{safe_repo}/{ref}/"


def get_remote_commit_sha(repo_url: str, ref_name: str) -> str | None:
    try:
        g = git.Git()
        remote_output = g.ls_remote(repo_url, ref_name)
        if remote_output:
            commit_sha = remote_output.split("\t")[0]
            return commit_sha
        else:
            logger.warning(
                f"Reference '{ref_name}' not found or no output from ls-remote for '{repo_url}'."
            )
            return None
    except git.exc.GitCommandError as e:
        logger.error(
            f"Git command error while getting remote SHA for '{repo_url}' ref '{ref_name}': {e}"
        )
        return None
    except Exception as e:
        logger.error(f"An unexpected error occurred while getting remote SHA: {e}")
        return None


def build_cache_filename(repo_url: str, repo_ref: str) -> str:
    return (
        f"{repo_url.replace('//', '.').replace('/', '.').replace(':', '')}-{repo_ref}"
    )


def process_documents(source_info: GitSourceInfoExtended, base_repo_dir: Path) -> Path:
    try:
        embedder = DocumentEmbedding(
            embedding=DummyEmbedding(), git_directory=base_repo_dir
        )
        documents = embedder.collect_documents(source_info)
        if documents is None:
            logger.warning(
                f"No documents collected for {source_info.git_repo}@{source_info.ref}"
            )
            return None
        repo_path = embedder.get_repo_path(source_info)
        pickle_file_name = build_cache_filename(source_info.git_repo, source_info.ref)
        pickle_path = repo_path / pickle_file_name

        with open(pickle_path, "wb") as f:
            pickle.dump(documents, f)

        logger.info(
            f"Serialized {len(documents)} documents from {source_info.git_repo} to {pickle_path}"
        )
        return repo_path
    except Exception as e:
        logger.error(
            f"Error in processing documents for {source_info.git_repo}: {e}",
            exc_info=True,
        )
        return None


def upload_repo(
    s3_client: S3StorageClient,
    repo_path: Path,
    bucket_name: str,
    s3_prefix: str,
    metadata_map: dict[str, dict] | None = None,
) -> dict[str, int]:
    stats = Counter()
    files_to_upload = [f for f in repo_path.rglob("*") if f.is_file()]
    stats["total"] = len(files_to_upload)
    logger.info(
        f"Found {stats['total']} files to upload from {repo_path} to {s3_prefix}"
    )
    for file in files_to_upload:
        relative_key = file.relative_to(repo_path).as_posix()
        s3_key = f"{s3_prefix.rstrip('/')}/{relative_key}"
        metadata = metadata_map.get(file.name) if metadata_map else None

        try:
            s3_client.upload_file(bucket_name, s3_key, str(file), metadata)
            stats["uploaded"] += 1
        except S3Error as e:
            logger.error(f"Upload failed for {s3_key}: {e}")
            stats["failed"] += 1
        except Exception as e:
            logger.error(
                f"Unexpected error uploading {file} to {s3_key}: {e}",
                exc_info=True,
            )
            stats["failed"] += 1

    if stats["total"] > 0:
        logger.info(
            f"Upload status for {s3_prefix}: {stats['uploaded']} uploaded, {stats['failed']} failed out of {stats['total']} total."
        )
    else:
        logger.info(f"No files found to upload for {s3_prefix} in {repo_path}.")
    return dict(stats)


def process_repository(
    source_info: GitSourceInfoExtended,
    base_repo_dir: Path,
    bucket_name: str,
    s3_client: S3StorageClient,
):
    code_source = next(
        (src for src in source_info.source_info if src.source_type == "code"), None
    )
    if not code_source:
        logger.warning("No code source found.")
        return

    commit_sha = get_remote_commit_sha(code_source.git_repo, code_source.ref)
    if not commit_sha:
        logger.error(f"Can't resolve SHA for {code_source.git_repo}@{code_source.ref}")
        return

    if is_repo_synced(code_source, commit_sha, bucket_name, s3_client):
        logger.info(
            f"Repository {code_source.git_repo}@{code_source.ref} is already up to date"
        )
        return

    repo_path = process_documents(code_source, base_repo_dir)
    if not repo_path:
        logger.error(f"Failed to collect documents for {code_source.git_repo}")
        return

    sync_repo_to_s3(code_source, commit_sha, repo_path, bucket_name, s3_client)


def sync_repo_to_s3(
    source: GitSourceInfo,
    commit_sha: str,
    repo_path: Path,
    bucket_name: str,
    s3_client: S3StorageClient,
):
    s3_prefix = get_repo_s3_prefix(source.git_repo, source.ref)
    pickle_name = build_cache_filename(source.git_repo, source.ref)

    s3_client.delete_content(bucket_name, s3_prefix)
    time.sleep(3)
    upload_repo(
        s3_client=s3_client,
        repo_path=repo_path,
        bucket_name=bucket_name,
        s3_prefix=s3_prefix,
        metadata_map={pickle_name: {"commit-sha": commit_sha}},
    )


def is_repo_synced(
    source: GitSourceInfo,
    current_sha: str,
    bucket_name: str,
    s3_client: S3StorageClient,
) -> bool:
    s3_prefix = get_repo_s3_prefix(source.git_repo, source.ref)
    pickle_name = build_cache_filename(source.git_repo, source.ref)

    cached_sha = s3_client.get_object_metadata(
        bucket_name, f"{s3_prefix}{pickle_name}", SHA_COMMIT_META_KEY
    )
    return cached_sha == current_sha


if __name__ == "__main__":
    GIT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    parsed = parse_payload(json_str)
    process_repository(
        source_info=parsed,
        base_repo_dir=GIT_DIRECTORY,
        bucket_name=DEFAULT_BUCKET_NAME,
        s3_client=s3_storage_client,
    )
