import logging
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

from s3_storage_client import S3StorageClient

load_dotenv()

logger = logging.getLogger(__name__)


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
    try:
        g = git.Git()
        # Is it correct?
        # Should it be remote_output = g.ls_remote(repo_url, f"refs/tags/{ref_name}^{{}}")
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


def collect_and_serialize_documents(
    source_info: GitSourceInfo,
    git_work_dir: Path,
) -> tuple[Path, str] | None:
    try:
        embedder = DocumentEmbedding(
            embedding=DummyEmbedding(), git_directory=git_work_dir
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
        return repo_path, pickle_file_name
    except Exception as e:
        logger.error(
            f"Error in processing documents for {source_info.git_repo}: {e}",
            exc_info=True,
        )
        return None


def process_repository_payload(
    report_id: str,
    raw_source_info_list: List[Dict[str, Any]],
    s3_client: S3StorageClient,
) -> Dict[str, str]:
    logger.debug(
        f"Report ID {report_id}: Processing {len(raw_source_info_list)} raw source info items."
    )

    if not raw_source_info_list:
        logger.info(f"Report ID {report_id}: No raw source info items provided.")
        return {"status": "successful", "message": "No source_info items provided."}

    try:
        typed_source_info = GitSourceInfoExtended(
            report_id=report_id,
            source_info=[
                GitSourceInfo.model_validate(si) for si in raw_source_info_list
            ],
        )
    except Exception as e:
        logger.error(f"[{report_id}] Validation failed: {e}", exc_info=True)
        return {"status": "error", "message": f"Validation error: {str(e)}"}

    try:
        process_repository(typed_source_info, s3_client)
        return {"status": "successful", "message": f"Processed {report_id}"}
    except Exception as e:
        logger.critical(f"[{report_id}] Processing failed: {e}", exc_info=True)
        return {"status": "error", "message": f"Processing error: {str(e)}"}


def process_repository(
    source_info_extended: GitSourceInfoExtended, s3_client: S3StorageClient
):
    logger.debug(
        f"Orchestrating processing for report ID: {source_info_extended.report_id}"
    )
    for source in source_info_extended.source_info:
        if source.source_type == "code":
            process_code_source(source, s3_client)
        else:
            logger.info(
                f"Skipping source with type '{source.source_type}' for "
                f"{source.git_repo}@{source.ref}"
            )


def process_code_source(source: GitSourceInfo, s3_client: S3StorageClient):
    logger.info(f"Processing code source: {source.git_repo}@{source.ref}")
    commit_sha = resolve_remote_repo_sha(source.git_repo, source.ref)
    if not commit_sha:
        logger.error(f"Can't resolve SHA for {source.git_repo}@{source.ref}")
        return

    if is_repo_synced(s3_client, source, commit_sha):
        logger.info(f"Repository {source.git_repo}@{source.ref} is already up to date")
        return

    with tempfile.TemporaryDirectory() as temp_dir:
        logger.info(f"Created temporary directory for git operations: {temp_dir}")
        work_dir = Path(temp_dir)
        result = collect_and_serialize_documents(source, work_dir)
        if not result:
            logger.error(
                f"Failed to collect documents for {source.git_repo}. Aborting sync."
            )
            return
        repo_path, pickle_file_name = result
        s3_prefix = get_repo_s3_prefix(source.git_repo, source.ref)
        try:
            logger.info(
                f"Step 1: Performing generic sync for {repo_path} to {s3_prefix}"
            )
            s3_client.sync_directory(
                bucket=DEFAULT_BUCKET_NAME,
                local_path=repo_path,
                s3_prefix=s3_prefix,
            )
        except Exception as e:
            logger.error(f"Generic directory sync failed: {e}", exc_info=True)
            return
        try:
            logger.info(f"Step 2: Applying specific metadata to {pickle_file_name}")
            pickle_file_path = repo_path / pickle_file_name
            pickle_s3_key = f"{s3_prefix.rstrip('/')}/{pickle_file_name}"
            metadata = {SHA_COMMIT_META_KEY: commit_sha}

            s3_client.upload_file(
                bucket=DEFAULT_BUCKET_NAME,
                object_name=pickle_s3_key,
                file_path=pickle_file_path,
                metadata=metadata,
            )
            logger.info(f"Successfully applied metadata to {pickle_s3_key}")
        except Exception as e:
            logger.error(f"Failed to apply metadata to pickle file: {e}", exc_info=True)


def is_repo_synced(s3_client: S3StorageClient, source: GitSourceInfo, sha: str) -> bool:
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
        logger.error(f"S3 error checking metadata for {key}: {e}")
        return True
