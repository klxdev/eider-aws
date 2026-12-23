#!/bin/sh
# Live check of Lambda response streaming (live/lambda_stream.ei) against real AWS: makes a role
# and a Node.js function named eider-aws-test-<id> with the AWS CLI, runs the check, deletes both.
# Not part of scripts/test.sh. Needs AWS_PROFILE, `aws` and `zip` or python3.
here=$(cd "$(dirname "$0")/.." && pwd -P)
. "$here/scripts/env.sh"
export AWS_REGION="${AWS_REGION:-us-east-1}" AWS_PAGER=
n=eider-aws-test-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')
d=$(mktemp -d)
cleanup() {
  aws lambda delete-function --function-name "$n" > /dev/null 2>&1
  aws iam delete-role --role-name "$n" > /dev/null 2>&1
  aws lambda get-function --function-name "$n" > /dev/null 2>&1 && echo "FAIL  function $n is still there"
  aws iam get-role --role-name "$n" > /dev/null 2>&1 && echo "FAIL  role $n is still there"
  rm -rf "$d"
}
trap cleanup EXIT
cat > "$d/index.mjs" <<'JS'
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
export const handler = awslambda.streamifyResponse(async (event, out) => {
  for (const w of ["one ", "two ", "three "]) { out.write(w); await pause(1000); }
  out.end();
});
JS
(cd "$d" && python3 -I -c 'import zipfile; zipfile.ZipFile("f.zip", "w").write("index.mjs")')
arn=$(aws iam create-role --role-name "$n" --query Role.Arn --output text --assume-role-policy-document '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}') || exit 1
# a new role takes a few seconds before Lambda may assume it
i=0
until aws lambda create-function --function-name "$n" --runtime nodejs22.x --handler index.handler --role "$arn" --timeout 15 --zip-file "fileb://$d/f.zip" > "$d/log" 2>&1; do
  i=$((i + 1)); [ $i -lt 12 ] || { cat "$d/log"; exit 1; }
  sleep 5
done
aws lambda wait function-active-v2 --function-name "$n" || exit 1
echo "ok    function $n"
LAMBDA_FUNCTION=$n ei run "$here/live/lambda_stream.ei"
