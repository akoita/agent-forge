#!/bin/bash
# Writes 1 to the reward file when /app/hello.txt has the expected content.
if [ "$(cat /app/hello.txt 2>/dev/null)" = "Hello from Agent Forge" ]; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi
