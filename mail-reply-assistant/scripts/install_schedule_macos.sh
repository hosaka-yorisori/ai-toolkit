#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${ACCOUNT:-}" ]]; then
  echo "ERROR: ACCOUNT env var is required (e.g. ACCOUNT=info@acme.example.com)" >&2
  exit 1
fi

LABEL="com.mailreplyassistant.runonce.${ACCOUNT}"
PLIST="${HOME}/Library/LaunchAgents/${LABEL}.plist"
LOG_DIR="${HOME}/.mail-reply-assistant/accounts/${ACCOUNT}/logs"
INTERVAL_SECONDS="${INTERVAL_SECONDS:-1800}"

CMD_PATH="$(command -v mail-reply-assistant || true)"
if [[ -z "${CMD_PATH}" ]]; then
  echo "ERROR: mail-reply-assistant not found in PATH." >&2
  exit 1
fi

mkdir -p "${LOG_DIR}"
mkdir -p "$(dirname "${PLIST}")"

cat > "${PLIST}" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${CMD_PATH}</string>
    <string>run-once</string>
    <string>--account</string>
    <string>${ACCOUNT}</string>
  </array>
  <key>StartInterval</key>
  <integer>${INTERVAL_SECONDS}</integer>
  <key>RunAtLoad</key>
  <false/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/launchd.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/launchd.err.log</string>
</dict>
</plist>
PLIST

launchctl unload "${PLIST}" 2>/dev/null || true
launchctl load "${PLIST}"
echo "Installed launchd agent: ${PLIST}"
echo "Running mail-reply-assistant run-once --account ${ACCOUNT} every ${INTERVAL_SECONDS}s."
