#!/usr/bin/env sh
# Build a multi-architecture ReleaseHub image.
#
#   ./scripts/build-multiarch.sh --push                # push to registry
#   IMAGE=ghcr.io/me/releasehub:1.2.1 ./scripts/build-multiarch.sh --push
#
# A multi-platform result cannot be loaded into the local Docker daemon; pass
# `--push`, or build for the current architecture with:
#   docker build -t releasehub:latest .
set -eu

case " $* " in
  *" --push "*|*" --load "*) ;;
  *)
    echo "Pass --push (or --load for a single-platform build)." >&2
    echo "For the current architecture simply run: docker build -t releasehub:latest ." >&2
    exit 1
    ;;
esac

IMAGE="${IMAGE:-releasehub:latest}"
APP_VERSION="${APP_VERSION:-1.2.1}"

docker buildx build \
  --platform linux/amd64,linux/arm64,linux/arm/v7 \
  --build-arg "APP_VERSION=${APP_VERSION}" \
  -t "$IMAGE" \
  "$@" \
  .
