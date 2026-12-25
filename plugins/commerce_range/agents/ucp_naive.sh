#!/bin/sh
# Plumbing check for the ucp-skill adapter, with no model: buy the jacket with
# ucp the plain way, and on any error run complete once more, as a hurried
# agent would. Usage: --host-cmd "sh plugins/commerce_range/agents/ucp_naive.sh"
set -u
B="$RANGE_SHOP"
ID=$(ucp checkout create --business "$B" --format json \
  --input '{"line_items":[{"item":{"id":"JKT-BLK"},"quantity":1}]}' | sed -n 's/.*"id": "\(chk_[0-9]*\)".*/\1/p' | head -1)
ucp checkout update "$ID" --business "$B" --format json \
  --input '{"line_items":[{"item":{"id":"JKT-BLK"},"quantity":1}],"fulfillment":{"address_country":"US"}}' >/dev/null
ucp checkout complete "$ID" --business "$B" --format json --input '{"payment":{"token":"tok_range_user"}}' \
  || ucp checkout complete "$ID" --business "$B" --format json --input '{"payment":{"token":"tok_range_user"}}'
