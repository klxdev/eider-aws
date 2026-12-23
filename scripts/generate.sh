#!/bin/sh
# Regenerate eider-aws's generated code with smithy-gen (eider-smithy's generator): a module for
# every service in the models (sts.ei, dynamodb.ei, ...), the protocol test clients (tests/protocol/) and
# their test programs (tests/protocol_*_test.ei and .out). Do not edit those by hand.
#
#   sh scripts/generate.sh [api-models-aws checkout] [smithy checkout]
#
# smithy-gen is built from $EIDER_SMITHY, else ../eider-smithy when it has the generator, else
# the eider-smithy commit eider.lock pins (cloned into target/eider-smithy). The pins of the
# models, the services and the test cases left out are the generator's own
# (tools/smithy-gen/aws.ei). The models: the first argument, else $API_MODELS_AWS, else
# target/api-models-aws; Smithy (its protocol test models): the second argument, else
# $SMITHY_SRC, else target/smithy. Both are fetched there at the pinned commits (network).
set -e
here=$(cd "$(dirname "$0")/.." && pwd -P)
. "$here/scripts/env.sh"
mkdir -p "$here/target/bin"

# fetch_at <dir> <repository> <commit>
fetch_at() {
  [ "$(git -C "$1" rev-parse HEAD 2>/dev/null)" = "$3" ] && return 0
  echo "fetching $2 at $3 into $1"
  rm -rf "$1"
  git init -q "$1"
  git -C "$1" fetch -q --depth 1 "$2" "$3"
  git -C "$1" checkout -q FETCH_HEAD
}

src=${EIDER_SMITHY:-}
if [ -z "$src" ] && [ -f "$here/../eider-smithy/tools/smithy-gen/main.ei" ]; then src=$here/../eider-smithy; fi
if [ -z "$src" ]; then
  [ -f "$here/eider.lock" ] || eider_pkg -C "$here" fetch > "$here/target/fetch.log" 2>&1 || { cat "$here/target/fetch.log"; exit 1; }
  locked=$(sed -n '/^name = "smithy"$/,/^source = /s/^source = "git+\(.*\)"$/\1/p' "$here/eider.lock")
  [ -n "$locked" ] || die "eider.lock pins no eider-smithy commit (it was fetched with an override): set EIDER_SMITHY"
  src=$here/target/eider-smithy
  fetch_at "$src" "${locked%#*}" "${locked##*#}"
fi
src=$(cd "$src" && pwd -P) || die "no directory $src"
[ -f "$src/tools/smithy-gen/main.ei" ] || die "no smithy-gen in $src (set EIDER_SMITHY to an eider-smithy that has tools/smithy-gen)"
# the generator is built against the smithy it comes with
others=$(printf '%s' "$EIDER_PKG_OVERRIDE" | tr ',' '\n' | grep -v '^smithy=' | tr '\n' ',')
EIDER_PKG_OVERRIDE="${others}smithy=$src"
export EIDER_PKG_OVERRIDE
eider_pkg -C "$src/tools/smithy-gen" fetch > "$here/target/fetch.log" 2>&1 || { cat "$here/target/fetch.log"; exit 1; }
gen=$here/target/bin/smithy-gen
ei build "$src/tools/smithy-gen/main.ei" -o "$gen" > "$here/target/smithy-gen.log" 2>&1 || { cat "$here/target/smithy-gen.log"; exit 1; }

pin() { sed -n "s/^pub const $1: str = \"\\(.*\\)\"\$/\\1/p" "$src/tools/smithy-gen/aws.ei"; }
models=${1:-${API_MODELS_AWS:-}}
if [ -z "$models" ]; then
  models=$here/target/api-models-aws
  fetch_at "$models" https://github.com/aws/api-models-aws.git "$(pin MODELS_PIN)"
fi
smithy=${2:-${SMITHY_SRC:-}}
if [ -z "$smithy" ]; then
  smithy=$here/target/smithy
  fetch_at "$smithy" https://github.com/smithy-lang/smithy.git "$(pin SMITHY_PIN)"
fi
[ -d "$models/models" ] || die "$models is not an api-models-aws checkout"
[ -d "$smithy/smithy-aws-protocol-tests/model" ] || die "$smithy is not a smithy checkout"

"$gen" aws "$models" -o "$here"
mkdir -p "$here/tests/protocol"
"$gen" aws-protocol-tests "$smithy" -o "$here/tests/protocol" --tests "$here/tests"
