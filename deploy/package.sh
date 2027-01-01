#!/usr/bin/env bash
# Package the binaries exercised by the smoke tests, on the same Linux runner.
set -euo pipefail
: "${VERSION:?}" "${GITHUB_SHA:?}" "${GITHUB_REPOSITORY:?}" "${GITHUB_REPOSITORY_OWNER:?}"
test "$(uname -sm)" = "Linux x86_64"
stage=$(mktemp -d)
mkdir dist
server=rattleforge-${VERSION}-linux-amd64
worker=rattleforge-runner-${VERSION}-linux-amd64
mkdir -p "$stage/$server/bin" "$stage/$worker/runner" "$stage/$server/deploy" "$stage/$worker/deploy"
install -m755 bin/rattleforge bin/rattleforge_ssh "$stage/$server/bin/"
install -m755 runner/{rattleforge_runner,linux_executor,native_executor,windows_job,transfers,masking}.py "$stage/$worker/runner/"
cp runner/{LINUX,NATIVE,README}.md "$stage/$worker/runner/"
cp -r deploy/server "$stage/$server/deploy"
cp -r deploy/runner "$stage/$worker/deploy"
install -d -m0755 "$stage/$server/ci"
install -m0644 ci/{planner.py,scheduler.py,board.py,housekeeping.py,vm_controller.py,README.md} "$stage/$server/ci/"
(cd "$stage/$server/ci" && /usr/bin/python3 -EsB -c "import board, planner, scheduler, housekeeping")
# Keep documentation links usable from the extracted archive, including
# protocol references, benchmark data and runner installation instructions.
cp --parents README.md MODULE.bazel api/automation.{json,rt} forge_{git,git_http,pull,ssh}/README.md \
  docs/forgejo-comparison.{md,csv} docs/design/*.html bench/forgejo/{README,KANBAN}.md bench/workers/README.md \
  deploy/runner/README.md runner/{README,LINUX,NATIVE}.md "$stage/$server/"
mkdir -p "$stage/$server/docs/licenses"
cp docs/{actions,runner-power,automation,boards,ci-files,fang-packages,git-transport,history,mcp,web-interface}.md "$stage/$server/docs/"
cp docs/licenses/markdown-it-MIT.txt docs/licenses/rattle-fang-favicon-Apache-2.0.txt "$stage/$server/docs/licenses/"
cp forge_ssh/README.md "$stage/$server/SSH.md"
for service in "$server" "$worker"; do
  printf '%s\n' "$GITHUB_SHA" > "$stage/$service/REVISION"
  tar --owner=0 --group=0 --numeric-owner -C "$stage" -czf "dist/$service.tar.gz" "$service"
  tar -tzf "dist/$service.tar.gz"
done
(cd dist && sha256sum rattleforge-*.tar.gz > SHA256SUMS)
registry="ghcr.io/${GITHUB_REPOSITORY_OWNER,,}"
images=()
for component in server runner; do
  image=rattleforge
  if [[ $component == runner ]]; then image=rattleforge-runner; fi
  ref="$registry/$image:$VERSION"
  docker build --pull --platform=linux/amd64 --file "deploy/$component/Dockerfile" \
    --label "org.opencontainers.image.source=https://github.com/$GITHUB_REPOSITORY" \
    --label "org.opencontainers.image.version=$VERSION" \
    --label "org.opencontainers.image.revision=$GITHUB_SHA" --tag "$ref" .
  docker run --rm --network none --entrypoint /bin/sh "$ref" -ec 'test "$(id -u)" != 0 && git --version'
  if [[ $component == runner ]]; then
    docker run --rm --network none "$ref" --help
  else
    docker run --rm --network none --entrypoint /bin/sh "$ref" -ec '
      for binary in rattleforge rattleforge_ssh; do
        file=$(command -v "$binary")
        test -x "$file"
        if ldd "$file" 2>&1 | grep -q "not found"; then exit 1; fi
      done
      cd /opt/rattleforge-ci
      /usr/bin/python3 -EsB -c "import board, planner, scheduler, housekeeping"'
  fi
  images+=("$ref")
done
docker save "${images[@]}" | gzip -1 > dist/images.tar.gz
(cd dist && sha256sum images.tar.gz > images.sha256)
