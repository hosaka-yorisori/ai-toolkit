#!/usr/bin/env bash
set -euo pipefail

# Wrapper to run the assistant once. Designed to be invoked by launchd / cron /
# Task Scheduler. Logs go to ~/.mail-reply-assistant/logs/app.log.

mail-reply-assistant run-once
