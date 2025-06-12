import logging
import os
import pickle
import tempfile
from pathlib import Path
from typing import Any, Dict, List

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

# TODO. Remove?
load_dotenv()


class DummyEmbedding:
    def __str__(self):
        return "DummyEmbedding"


SHA_COMMIT_META_KEY = "x-amz-meta-commit-sha"
DEFAULT_BUCKET_NAME = "cloud-syncer"


class GitSourceInfoExtended(BaseModel):
    report_id: str
    source_info: List[GitSourceInfo]


def get_repo_s3_prefix(repo_url: str, ref: str) -> str:
    safe_repo = repo_url.replace("https://", "").replace("/", ".").replace(":", "")
    return f"{safe_repo}/{ref}/"


def resolve_remote_repo_sha(repo_url: str, ref_name: str) -> str | None:
    current_logger = logging.getLogger(__name__)
    try:
        g = git.Git()
        # Is it correct?
        # Should it be remote_output = g.ls_remote(repo_url, f"refs/tags/{ref_name}^{{}}")
        remote_output = g.ls_remote(repo_url, ref_name)
        if remote_output:
            commit_sha = remote_output.split("\t")[0]
            return commit_sha
        else:
            current_logger.warning(
                f"Reference '{ref_name}' not found or no output from ls-remote for '{repo_url}'."
            )
            return None
    except git.exc.GitCommandError as e:
        current_logger.error(
            f"Git command error while getting remote SHA for '{repo_url}' ref '{ref_name}': {e}"
        )
        return None
    except Exception as e:
        current_logger.error(
            f"An unexpected error occurred while getting remote SHA: {e}"
        )
        return None


def build_cache_filename(repo_url: str, repo_ref: str) -> str:
    return (
        f"{repo_url.replace('//', '.').replace('/', '.').replace(':', '')}-{repo_ref}"
    )


def collect_and_serialize_documents(
    source_info: GitSourceInfo,
    git_work_dir: Path,
) -> tuple[Path, str] | None:
    current_logger = logging.getLogger(__name__)
    try:
        embedder = DocumentEmbedding(
            embedding=DummyEmbedding(), git_directory=git_work_dir
        )
        documents = embedder.collect_documents(source_info)
        if documents is None:
            current_logger.warning(
                f"No documents collected for {source_info.git_repo}@{source_info.ref}"
            )
            return None
        repo_path = embedder.get_repo_path(source_info)
        pickle_file_name = build_cache_filename(source_info.git_repo, source_info.ref)
        pickle_path = repo_path / pickle_file_name

        with open(pickle_path, "wb") as f:
            pickle.dump(documents, f)

        current_logger.info(
            f"Serialized {len(documents)} documents from {source_info.git_repo} to {pickle_path}"
        )
        return repo_path, pickle_file_name
    except Exception as e:
        current_logger.error(
            f"Error in processing documents for {source_info.git_repo}: {e}",
            exc_info=True,
        )
        return None


def process_repository_payload(
    report_id: str,
    raw_source_info_list: List[Dict[str, Any]],
    s3_config: S3Config,
) -> Dict[str, str]:
    setup_logging()
    local_logger = logging.getLogger(__name__)

    local_logger.debug(
        f"Report ID {report_id} (PID {os.getpid()}): Processing {len(raw_source_info_list)} raw source info items."
    )

    try:
        s3_client_local = S3StorageClient(
            endpoint=s3_config.endpoint,
            access_key=s3_config.access_key,
            secret_key=s3_config.secret_key,
            secure=s3_config.secure,
            retries=s3_config.retries,
            backoff_factor=s3_config.backoff_factor,
        )
        local_logger.debug(
            f"S3StorageClient initialized in PID {os.getpid()} for Report ID {report_id}"
        )
    except Exception as e:
        local_logger.critical(
            f"Failed to initialize S3StorageClient in process {os.getpid()}: {e}",
            exc_info=True,
        )
        return {
            "status": "error",
            "message": f"S3 client initialization failed in process: {str(e)}",
        }

    if not raw_source_info_list:
        local_logger.info(f"Report ID {report_id}: No raw source info items provided.")
        return {"status": "successful", "message": "No source_info items provided."}

    try:
        typed_source_info = GitSourceInfoExtended(
            report_id=report_id,
            source_info=[
                GitSourceInfo.model_validate(si) for si in raw_source_info_list
            ],
        )
    except Exception as e:
        local_logger.error(f"[{report_id}] Validation failed: {e}", exc_info=True)
        return {"status": "error", "message": f"Validation error: {str(e)}"}

    try:
        process_repository(typed_source_info, s3_client_local)
        return {"status": "successful", "message": f"Processed {report_id}"}
    except Exception as e:
        local_logger.critical(f"[{report_id}] Processing failed: {e}", exc_info=True)
        return {"status": "error", "message": f"Processing error: {str(e)}"}
    finally:
        pass


def process_repository(
    source_info_extended: GitSourceInfoExtended, s3_client: S3StorageClient
):
    current_logger = logging.getLogger(__name__)
    current_logger.debug(
        f"Orchestrating processing for report ID: {source_info_extended.report_id}"
    )
    for source in source_info_extended.source_info:
        if source.source_type == "code":
            process_code_source(source, s3_client)
        else:
            current_logger.info(
                f"Skipping source with type '{source.source_type}' for "
                f"{source.git_repo}@{source.ref}"
            )


def process_code_source(source: GitSourceInfo, s3_client: S3StorageClient):
    current_logger = logging.getLogger(__name__)
    current_logger.info(f"Processing code source: {source.git_repo}@{source.ref}")
    commit_sha = resolve_remote_repo_sha(source.git_repo, source.ref)
    if not commit_sha:
        current_logger.error(f"Can't resolve SHA for {source.git_repo}@{source.ref}")
        return

    if is_repo_synced(s3_client, source, commit_sha):
        current_logger.info(
            f"Repository {source.git_repo}@{source.ref} is already up to date"
        )
        return

    with tempfile.TemporaryDirectory() as temp_dir:
        current_logger.info(
            f"Created temporary directory for git operations: {temp_dir}"
        )
        work_dir = Path(temp_dir)
        result = collect_and_serialize_documents(source, work_dir)
        if not result:
            current_logger.error(
                f"Failed to collect documents for {source.git_repo}. Aborting sync."
            )
            return
        repo_path, pickle_file_name = result
        s3_prefix = get_repo_s3_prefix(source.git_repo, source.ref)
        try:
            current_logger.info(
                f"Step 1: Performing generic sync for {repo_path} to {s3_prefix}"
            )
            s3_client.sync_directory(
                bucket=DEFAULT_BUCKET_NAME,
                local_path=repo_path,
                s3_prefix=s3_prefix,
            )
        except Exception as e:
            current_logger.error(f"Generic directory sync failed: {e}", exc_info=True)
            return
        try:
            current_logger.info(
                f"Step 2: Applying specific metadata to {pickle_file_name}"
            )
            pickle_file_path = repo_path / pickle_file_name
            pickle_s3_key = f"{s3_prefix.rstrip('/')}/{pickle_file_name}"
            metadata = {SHA_COMMIT_META_KEY: commit_sha}

            s3_client.upload_file(
                bucket=DEFAULT_BUCKET_NAME,
                object_name=pickle_s3_key,
                file_path=pickle_file_path,
                metadata=metadata,
            )
            current_logger.info(f"Successfully applied metadata to {pickle_s3_key}")
        except Exception as e:
            current_logger.error(
                f"Failed to apply metadata to pickle file: {e}", exc_info=True
            )


def is_repo_synced(s3_client: S3StorageClient, source: GitSourceInfo, sha: str) -> bool:
    current_logger = logging.getLogger(__name__)
    s3_prefix = get_repo_s3_prefix(source.git_repo, source.ref)
    key = f"{s3_prefix}{build_cache_filename(source.git_repo, source.ref)}"
    try:
        cached_sha = s3_client.get_object_metadata(
            DEFAULT_BUCKET_NAME, key, SHA_COMMIT_META_KEY
        )
        return cached_sha == sha
    except S3Error as e:
        if e.code == "NoSuchKey":
            return False
        current_logger.error(f"S3 error checking metadata for {key}: {e}")
        return True
