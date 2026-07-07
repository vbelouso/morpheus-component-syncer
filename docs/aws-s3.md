# Testing With AWS S3

This guide describes how to run an end-to-end test of the Exploit Intelligence Component Syncer against a real AWS S3 bucket.

## Prerequisites

- AWS CLI installed and configured with an account that has IAM permissions to create users, policies, and S3 buckets
- Python virtual environment set up (refer to the main README)
- A mock backend or a running ExploitIQ backend API

## Procedure

### 1. Create the S3 Bucket

Create a bucket in your preferred region. This example uses `us-east-2`.

```bash
aws s3api create-bucket \
  --bucket exploitiq-component-syncer-tests \
  --region us-east-2 \
  --create-bucket-configuration LocationConstraint=us-east-2
```

> [!NOTE]
> Bucket names are globally unique. Replace `exploitiq-component-syncer-tests` with a name that is available in your account.

### 2. Create an IAM Policy

Create a least-privilege policy that grants access only to the test bucket.

```bash
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)

aws iam create-policy \
  --policy-name exploitiq-syncer-s3 \
  --policy-document "{
    \"Version\": \"2012-10-17\",
    \"Statement\": [{
      \"Effect\": \"Allow\",
      \"Action\": [\"s3:*\"],
      \"Resource\": [
        \"arn:aws:s3:::exploitiq-component-syncer-tests\",
        \"arn:aws:s3:::exploitiq-component-syncer-tests/*\"
      ]
    }]
  }"
```

### 3. Create an IAM User and Access Key

```bash
aws iam create-user --user-name exploitiq-syncer

aws iam attach-user-policy \
  --user-name exploitiq-syncer \
  --policy-arn "arn:aws:iam::${ACCOUNT_ID}:policy/exploitiq-syncer-s3"

aws iam create-access-key --user-name exploitiq-syncer
```

Record the `AccessKeyId` and `SecretAccessKey` from the output. You need them in the next step.

> [!IMPORTANT]
> The secret key is shown only once. Store it securely before proceeding.

### 4. Configure the Application

Create or update the `.env` file in the repository root with the credentials and bucket details:

```ini
S3_ENDPOINT=https://s3.us-east-2.amazonaws.com
S3_REGION=us-east-2
S3_ACCESS_KEY=<AccessKeyId>
S3_SECRET_KEY=<SecretAccessKey>
S3_BUCKET_NAME=exploitiq-component-syncer-tests
S3_UPLOAD_WORKERS=20
NUMBER_OF_WORKERS=1
JOB_COMPLETION_INDEX=0
API_ENDPOINT=http://localhost:8080/api/v1
AUTH_TOKEN=local-dev-token
```

Replace `<AccessKeyId>` and `<SecretAccessKey>` with the values from step 3.

### 5. Start the Mock Backend

The application reports processing results to `API_ENDPOINT` after each component. Start a local mock server that accepts all POST requests:

```bash
python3 -c "
from http.server import HTTPServer, BaseHTTPRequestHandler
class H(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(202)
        self.end_headers()
        print(f'POST {self.path} -> 202')
    def log_message(self, *a): pass
print('Mock backend listening on :8080')
HTTPServer(('0.0.0.0', 8080), H).serve_forever()
"
```

Keep this running in a separate terminal.

### 6. Run the Application

In a second terminal, trigger processing using one of the provided event files:

```bash
K_EVENT_PATH=events/event_single.json uv run python src/main.py
```

The application clones the repository, serializes documents, and uploads all files to the S3 bucket. With `S3_UPLOAD_WORKERS=20`, uploading approximately 5,000 files takes around two minutes.

Expected output at completion:

```text
INFO - Uploaded 5388/5388 files to github.com.openshift.kubernetes-metrics-server/...
INFO - Uploading and applying metadata for ...
INFO - Job completed successfully.
```

### 7. Verify the Metadata

After the application completes, verify that the pickle file contains the correct commit SHA metadata:

```bash
aws s3api head-object \
  --bucket exploitiq-component-syncer-tests \
  --region us-east-2 \
  --key "github.com.openshift.kubernetes-metrics-server/bcbf241cece8ef455be32a910f1570bae827b4a1/https.github.com.openshift.kubernetes-metrics-server-bcbf241cece8ef455be32a910f1570bae827b4a1" \
  --output text
```

Expected output:

```text
bytes   445787  binary/octet-stream  "..."  2026-...  AES256
METADATA        bcbf241cece8ef455be32a910f1570bae827b4a1
```

The `METADATA` row displays the `commit-sha` value, which confirms that the application uploaded the pickle correctly.

> [!NOTE]
> The AWS S3 Console displays the metadata key as `x-amz-meta-commit-sha`. The application reads it back via boto3, which normalizes the key to `commit-sha` by stripping the `x-amz-meta-` prefix. Both representations refer to the same value.

### 8. Verify Incremental Sync

Run the application a second time without clearing the bucket:

```bash
K_EVENT_PATH=events/event_single.json uv run python src/main.py
```

Expected output:

```text
INFO - Repository .../kubernetes-metrics-server@bcbf241... is already up to date
INFO - Job completed successfully.
```

The application detects that the commit SHA in S3 matches the current repository SHA and skips the clone and upload entirely.

## Teardown

To remove the test bucket contents and delete the IAM resources when testing is complete, run the following commands:

```bash
aws s3 rm s3://exploitiq-component-syncer-tests --recursive --region us-east-2
aws s3api delete-bucket --bucket exploitiq-component-syncer-tests --region us-east-2
aws iam detach-user-policy \
  --user-name exploitiq-syncer \
  --policy-arn "arn:aws:iam::${ACCOUNT_ID}:policy/exploitiq-syncer-s3"
aws iam delete-access-key \
  --user-name exploitiq-syncer \
  --access-key-id <AccessKeyId>
aws iam delete-user --user-name exploitiq-syncer
aws iam delete-policy --policy-arn "arn:aws:iam::${ACCOUNT_ID}:policy/exploitiq-syncer-s3"
```
