import pickle
import time
from pathlib import Path

import boto3
import git
from agent_morpheus_common_lib.data_models.input import (
    GitSourceInfo,
    SourceDocumentsInfo,
)
from agent_morpheus_common_lib.embedding.document_embedding import DocumentEmbedding
from botocore.exceptions import ClientError

s3 = boto3.client(
    "s3",
    endpoint_url="http://localhost:9000",
    aws_access_key_id="<PLACEHOLDER>",
    aws_secret_access_key="<PLACEHOLDER>",
)


class DummyEmbedding:
    def __str__(self):
        return "DummyEmbedding"


git_directory = Path("/tmp/git")
bucket_name = "cloud-syncer"

# TODO. Should we use ArtifactSourceInfo???
source_info = GitSourceInfo(
    git_repo="https://github.com/vbelouso/cluster-iq",
    ref="main",
    include=["**/*.go"],
    exclude=["tests/**"],
    source_type="code",
    type="git",
)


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
            print(
                f"Reference '{ref_name}' not found or no output from ls-remote for '{repo_url}'."
            )
            return None
    except git.exc.GitCommandError as e:
        print(
            f"Git command error while getting remote SHA for '{repo_url}' ref '{ref_name}': {e}"
        )
        return None
    except Exception as e:
        print(f"An unexpected error occurred while getting remote SHA: {e}")
        return None


def collect_and_serialize_documents(
    source_info: SourceDocumentsInfo, base_repo_dir: Path
) -> Path:
    embedder = DocumentEmbedding(embedding=DummyEmbedding, git_directory=base_repo_dir)
    documents = embedder.collect_documents(source_info)

    repo_path = embedder.get_repo_path(source_info)
    pickle_path = repo_path / "documents.pkl"
    pickle_path.parent.mkdir(parents=True, exist_ok=True)

    with open(pickle_path, "wb") as f:
        pickle.dump(documents, f)

    print(
        f"[{source_info.git_repo}] Serialized {len(documents)} documents to {pickle_path}"
    )
    return repo_path


def upload_repo_with_pickle(
    repo_path: Path, bucket: str, s3_prefix: str, commit_sha: str
):
    for file in repo_path.rglob("*"):
        if file.is_file():
            relative_key = file.relative_to(repo_path).as_posix()
            s3_key = f"{s3_prefix.rstrip('/')}/{relative_key}"

            extra_args = (
                {"Metadata": {"commit_sha": commit_sha}}
                if file.name == "documents.pkl"
                else {}
            )
            try:
                s3.upload_file(str(file), bucket, s3_key, ExtraArgs=extra_args)
                print(f"Uploaded: s3://{bucket}/{s3_key}")
            except ClientError as e:
                print(f"Upload failed: {s3_key} — {e}")


# Some fuck*n dirty hack since I didn't find aws s3 sync --delete analog in boto/minio
# Another edge case if a simultaneous scan of the same product is launched: how will it work? will there be a problem with the integrity of the repository? Discuss
# Validate again
def delete_s3_prefix_content(bucket: str, s3_prefix: str):
    objects_to_delete = []
    paginator = s3.get_paginator("list_objects_v2")
    try:
        pages = paginator.paginate(Bucket=bucket, Prefix=s3_prefix)
        for page in pages:
            if "Contents" in page:
                for obj in page["Contents"]:
                    objects_to_delete.append({"Key": obj["Key"]})
    except ClientError as e:
        print(f"Error listing objects for deletion: {e}")
        return

    if not objects_to_delete:
        print(f"No objects to delete in s3://{bucket}/{s3_prefix}.")
        return

    print(f"Deleting all content from s3://{bucket}/{s3_prefix}...")

    total_deleted = 0
    for i in range(0, len(objects_to_delete), 1000):
        batch = objects_to_delete[i : i + 1000]
        try:
            s3.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
            total_deleted += len(batch)
        except ClientError as e:
            print(f"Error deleting batch of files: {e}")

    if total_deleted > 0:
        print(
            f"Successfully deleted {total_deleted} objects from s3://{bucket}/{s3_prefix}."
        )


def process_repository(
    source_info: SourceDocumentsInfo, base_repo_dir: Path, bucket: str
):
    commit_sha = get_remote_commit_sha(source_info.git_repo, source_info.ref)
    if not commit_sha:
        print(f"Can't resolve SHA for {source_info.git_repo}@{source_info.ref}")
        return

    s3_prefix = get_repo_s3_prefix(source_info.git_repo, source_info.ref)
    documents_s3_key = f"{s3_prefix}documents.pkl"
    cached_sha = get_sha_from_s3_metadata(bucket, documents_s3_key)

    if cached_sha == commit_sha:
        print(f"Already up to date in S3: {documents_s3_key}")
        return

    repo_path = collect_and_serialize_documents(source_info, base_repo_dir)
    delete_s3_prefix_content(bucket_name, s3_prefix)
    # TODO, remove
    time.sleep(3)
    upload_repo_with_pickle(repo_path, bucket, s3_prefix, commit_sha)


def get_sha_from_s3_metadata(bucket: str, object_key: str) -> str:
    try:
        response = s3.head_object(
            Bucket=bucket,
            Key=object_key,
        )
        return response["Metadata"].get("commit_sha")
    except ClientError as e:
        if e.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
            return None
        else:
            print(f"Failed to get S3 object metadata for {object_key}: {e}")
            return None


process_repository(
    source_info=source_info, base_repo_dir=git_directory, bucket=bucket_name
)
