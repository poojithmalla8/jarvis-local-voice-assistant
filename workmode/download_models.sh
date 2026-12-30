#!/usr/bin/env bash
# Download local CPU ONNX models for jarvis-workmode-vision (100% free, Apache-2.0, OpenCV Zoo).
set -euo pipefail

DEST="${1:-/mnt/ssd/voice-assistant/workmode/models}"
mkdir -p "$DEST"

download_and_verify() {
  local name="$1"
  local url="$2"
  local expected_sha="$3"
  local out="$DEST/$name"
  if [[ -f "$out" ]]; then
    local got
    got="$(sha256sum "$out" | awk '{print $1}')"
    if [[ "$got" == "$expected_sha" ]]; then
      echo "OK (cached): $out"
      return 0
    fi
  fi
  echo "Downloading $name..."
  curl -fsSL -o "$out.tmp" "$url"
  local got
  got="$(sha256sum "$out.tmp" | awk '{print $1}')"
  if [[ "$got" != "$expected_sha" ]]; then
    rm -f "$out.tmp"
    echo "ERROR: SHA256 mismatch for $name (expected $expected_sha, got $got)" >&2
    exit 1
  fi
  mv "$out.tmp" "$out"
  echo "OK: $out"
}

download_and_verify \
  "palm_detection_mediapipe_2023feb.onnx" \
  "https://github.com/opencv/opencv_zoo/raw/main/models/palm_detection_mediapipe/palm_detection_mediapipe_2023feb.onnx" \
  "78ff51c38496b7fc8b8ebdb6cc8c1abb02fa6c38427c6848254cdaba57fcce7c"
