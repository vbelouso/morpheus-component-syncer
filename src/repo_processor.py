import logging
import os
import pickle
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import git
from dotenv import load_dotenv
from exploit_iq_commons.data_models.input import (
    SourceDocumentsInfo,
)
from exploit_iq_commons.utils.dep_tree import C_CPLUSPLUS_EXTENSIONS
from exploit_iq_commons.utils.document_embedding import DocumentEmbedding
from exploit_iq_commons.utils.source_rpm_downloader import RPMDependencyManager
from botocore.exceptions import ClientError
from pydantic import BaseModel, ValidationError

from logger import setup_logging
from s3_storage_client import S3Config, S3StorageClient

load_dotenv()


class DummyEmbedding:
    def __str__(self):
        return "DummyEmbedding"


class RepoProcessorError(Exception):
    pass


class S3UnavailableError(RepoProcessorError):
    pass


class GitRemoteError(RepoProcessorError):
    pass


class GitRefNotFoundError(RepoProcessorError):
    pass


class DocumentCollectionError(RepoProcessorError):
    pass


class PayloadValidationError(RepoProcessorError):
    pass


SHA_COMMIT_META_KEY = "commit-sha"



class SourceInfoExtended(BaseModel):
    report_id: str
    source_info: List[SourceDocumentsInfo]


def get_repo_s3_prefix(repo_url: str, ref: str) -> str:
    safe_repo = repo_url.replace("https://", "").replace("/", ".").replace(":", "")
    return f"{safe_repo}/{ref}/"


def is_full_sha1(s: str) -> bool:
    sha1_regex = r"^[0-9a-fA-F]{40}$"
    return len(s) == 40 and bool(re.match(sha1_regex, s, re.IGNORECASE))


def resolve_remote_repo_sha(repo_url: str, ref_name: str) -> str | None:
    current_logger = logging.getLogger(__name__)

    if is_full_sha1(ref_name):
        current_logger.debug(f"Ref '{ref_name}' is a full SHA. Validating existence...")
        temp_dir = tempfile.mkdtemp()
        try:
            repo = git.Repo.init(temp_dir, bare=True)
            origin = repo.create_remote("origin", repo_url)
            origin.fetch(ref_name, depth=1)
            current_logger.info(
                f"Validation successful: SHA '{ref_name}' exists on remote."
            )
            return ref_name
        except git.exc.GitCommandError as e:
            current_logger.error(
                f"Failed to validate SHA '{ref_name}': not found on remote."
            )
            raise GitRefNotFoundError(
                f"SHA '{ref_name}' not found on remote {repo_url}"
            ) from e
        except Exception as e:
            current_logger.error(
                f"Unexpected error during SHA validation via fetch: {e}"
            )
            raise GitRemoteError(
                f"Failed to contact remote repository {repo_url} for SHA '{ref_name}'"
            ) from e
        finally:
            shutil.rmtree(temp_dir)
    else:
        current_logger.debug(f"Ref '{ref_name}' is a name. Resolving via ls-remote...")
        g = git.Git()
        try:
            # Is it correct?
            # Should it be remote_output = g.ls_remote(repo_url, f"refs/tags/{ref_name}^{{}}")
            remote_output = g.ls_remote(repo_url, ref_name)
            if not remote_output:
                current_logger.warning(
                    f"Failed to find ref '{ref_name}' on remote repository."
                )
                return None

            lines = remote_output.strip().split("\n")
            if len(lines) > 1:
                current_logger.error(
                    f"Reference '{ref_name}' is ambiguous and matches multiple objects."
                )
                # TODO. Maybe is better return raise RepoProcessorError(msg)
                return None

            commit_sha = lines[0].split("\t")[0]
            current_logger.info(f"Resolved ref '{ref_name}' to commit '{commit_sha}'.")
            return commit_sha
        except Exception as e:
            current_logger.error(
                f"Git command error while resolving '{ref_name}': {e}"
            )
            raise GitRemoteError(
                f"Failed to contact remote repository {repo_url} for ref '{ref_name}'"
            ) from e


def build_cache_filename(repo_url: str, repo_ref: str) -> str:
    return (
        f"{repo_url.replace('//', '.').replace('/', '.').replace(':', '')}-{repo_ref}"
    )


def collect_and_serialize_documents(
    source_info: SourceDocumentsInfo,
    git_work_dir: Path,
) -> tuple[Path, str] | None:
    current_logger = logging.getLogger(__name__)
    try:
        base_cache_dir = "./app_cache"
        pickle_dir, vdb_dir = (
            f"{base_cache_dir}/pickle",
            f"{base_cache_dir}/vdb",
        )
        embedder = DocumentEmbedding(
            embedding=DummyEmbedding(),
            git_directory=git_work_dir,
            pickle_cache_directory=pickle_dir,
            vdb_directory=vdb_dir,
        )
        current_logger.debug(
            f"DocumentEmbedding initialized with: git_directory='{git_work_dir}', "
            f"pickle_cache_directory='{pickle_dir}', vdb_directory='{vdb_dir}'"
        )
        is_c_project = any(str(p).endswith(tuple(C_CPLUSPLUS_EXTENSIONS)) for p in source_info.include)
        if is_c_project:
            rpm_cache_dir = ".cache/am_cache/rpms"
            Path(rpm_cache_dir).mkdir(parents=True, exist_ok=True)
            RPMDependencyManager.get_instance().set_rpm_cache_dir(rpm_cache_dir)

        documents = embedder.collect_documents(source_info)
        if documents is None:
            current_logger.warning(
                f"No documents collected for {source_info.git_repo}@{source_info.ref}"
            )
            raise DocumentCollectionError(
                f"No documents collected for {source_info.git_repo}@{source_info.ref}"
            )
        repo_path = embedder.get_repo_path(source_info)
        pickle_file_name = build_cache_filename(source_info.git_repo, source_info.ref)
        pickle_path = repo_path / pickle_file_name

        with open(pickle_path, "wb") as f:
            pickle.dump(documents, f)

        current_logger.info(
            f"Serialized {len(documents)} documents from {source_info.git_repo} to {pickle_path}"
        )
        return repo_path, pickle_file_name
    except RepoProcessorError:
        raise
    except Exception as e:
        current_logger.error(
            f"Failed to process documents for {source_info.git_repo}: {e}",
            exc_info=True,
        )
        raise DocumentCollectionError(
            f"Failed to process documents for {source_info.git_repo}"
        ) from e


def process_repository_payload(
    report_id: str,
    raw_source_info_list: List[Dict[str, Any]],
    s3_config: S3Config,
) -> Dict[str, str]:
    setup_logging()
    local_logger = logging.getLogger(__name__)
    pid = os.getpid()

    local_logger.debug(
        f"Report ID {report_id} (PID {pid}): Processing {len(raw_source_info_list)} raw source info items."
    )

    try:
        s3_client_local = S3StorageClient(
            endpoint=s3_config.endpoint,
            access_key=s3_config.access_key,
            secret_key=s3_config.secret_key,
            secure=s3_config.resolved_verify,
            retries=s3_config.retries,
            backoff_factor=s3_config.backoff_factor,
            bucket_name=s3_config.bucket_name,
        )
        local_logger.debug(
            f"S3StorageClient initialized in PID {os.getpid()} for Report ID {report_id}"
        )
    except Exception as e:
        raise S3UnavailableError("S3 storage is not available") from e

    if not raw_source_info_list:
        local_logger.info(f"Report ID {report_id}: No raw source info items provided.")
        return {"status": "successful", "message": "No source_info items provided."}

    try:
        typed_source_info = SourceInfoExtended(
            report_id=report_id,
            source_info=[
                SourceDocumentsInfo.model_validate(si) for si in raw_source_info_list
            ],
        )
    except ValidationError as e:
        raise PayloadValidationError(f"Invalid payload for report {report_id}") from e

    process_repository(typed_source_info, s3_client_local)

    return {"status": "successful", "message": f"Processed {report_id}"}


def process_repository(
    source_info_extended: SourceInfoExtended,
    s3_client: S3StorageClient,
):
    current_logger = logging.getLogger(__name__)
    report_id = source_info_extended.report_id
    current_logger.debug(f"Orchestrating processing for report ID: {report_id}")
    for source in source_info_extended.source_info:
        if source.type == "code":
            process_code_source(source, s3_client)
        else:
            current_logger.info(
                f"Skipping source with type '{source.type}' for "
                f"{source.git_repo}@{source.ref}"
            )


def process_code_source(
    source: SourceDocumentsInfo, s3_client: S3StorageClient
):
    current_logger = logging.getLogger(__name__)
    current_logger.info(f"Processing code source: {source.git_repo}@{source.ref}")
    commit_sha = resolve_remote_repo_sha(source.git_repo, source.ref)
    if not commit_sha:
        raise GitRefNotFoundError(
            f"Failed to resolve ref for {source.git_repo}@{source.ref}"
        )

    if is_repo_synced(s3_client, source, commit_sha):
        current_logger.info(
            f"Repository {source.git_repo}@{source.ref} is already up to date"
        )
        return

    with tempfile.TemporaryDirectory() as temp_dir:
        current_logger.debug(
            f"Created temporary directory for git operations: {temp_dir}"
        )
        work_dir = Path(temp_dir)
        result = collect_and_serialize_documents(source, work_dir)
        if not result:
            raise DocumentCollectionError(
                f"Failed to collect documents for {source.git_repo}"
            )
        repo_path, pickle_file_name = result
        s3_prefix = get_repo_s3_prefix(source.git_repo, source.ref)
        try:
            current_logger.info(f"Syncing directory {repo_path} to {s3_prefix}")
            s3_client.sync_directory(
                local_path=repo_path,
                s3_prefix=s3_prefix,
            )
        except Exception as e:
            raise S3UnavailableError("S3 storage is not available: sync failed") from e
        try:
            current_logger.info(
                f"Uploading and applying metadata for {pickle_file_name}"
            )
            pickle_file_path = repo_path / pickle_file_name
            pickle_s3_key = f"{s3_prefix.rstrip('/')}/{pickle_file_name}"
            metadata = {SHA_COMMIT_META_KEY: commit_sha}

            s3_client.upload_file(
                object_name=pickle_s3_key,
                file_path=pickle_file_path,
                metadata=metadata,
            )
            current_logger.debug(f"Successfully uploaded {pickle_s3_key}")
        except Exception as e:
            raise S3UnavailableError("S3 storage is not available: upload failed") from e


def is_repo_synced(
    s3_client: S3StorageClient, source: SourceDocumentsInfo, sha: str
) -> bool:
    current_logger = logging.getLogger(__name__)
    s3_prefix = get_repo_s3_prefix(source.git_repo, source.ref)
    key = f"{s3_prefix}{build_cache_filename(source.git_repo, source.ref)}"
    try:
        cached_sha = s3_client.get_object_metadata(
            key, SHA_COMMIT_META_KEY
        )
        return cached_sha == sha
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return False
        current_logger.error(f"S3 error checking metadata for {key}: {e}")
        raise S3UnavailableError("S3 storage is not available") from e
    except Exception as e:
        raise S3UnavailableError("S3 storage is not available") from e
