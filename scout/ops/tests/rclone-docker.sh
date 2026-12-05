#!/usr/bin/env bash
# Test stand-in for the rclone program. scout/ops/ci/ops.sh sets RCLONE to this file.
# It runs the pinned rclone image on the test network. The remote "mock" is the S3 mock of the test.
# The test folder is mounted at the same path, so local paths work in the container.
# The container runs as the host user. Thus the host can read and remove the files that rclone writes.
set -euo pipefail
: "${OPS_TEST_NET:?Set OPS_TEST_NET.}" "${OPS_TEST_WORK:?Set OPS_TEST_WORK.}" "${OPS_TEST_S3:?Set OPS_TEST_S3.}"
: "${RCLONE_IMAGE:?Set RCLONE_IMAGE.}"
exec docker run --rm -i --network "$OPS_TEST_NET" --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$OPS_TEST_WORK:$OPS_TEST_WORK" \
  -e RCLONE_CONFIG_MOCK_TYPE=s3 \
  -e RCLONE_CONFIG_MOCK_PROVIDER=Rclone \
  -e RCLONE_CONFIG_MOCK_ENDPOINT="http://$OPS_TEST_S3:8080" \
  -e RCLONE_CONFIG_MOCK_ACCESS_KEY_ID=test-access \
  -e RCLONE_CONFIG_MOCK_SECRET_ACCESS_KEY=test-secret \
  -e RCLONE_CONFIG_MOCK_FORCE_PATH_STYLE=true \
  "$RCLONE_IMAGE" --config /dev/null -q "$@"
